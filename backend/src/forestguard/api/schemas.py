"""Pydantic / GeoJSON models for the API [B6]. Geometry is GeoJSON in WGS84."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

Classification = Literal["legal", "partial", "illegal"]
StopKind = Literal["deposit", "border", "other"]
StageStatusName = Literal["pending", "running", "done", "failed"]
RunStatusName = Literal["queued", "running", "done", "failed"]


# --- GeoJSON ---------------------------------------------------------------


class Geometry(BaseModel):
    type: str
    coordinates: Any


class Feature(BaseModel):
    type: Literal["Feature"] = "Feature"
    id: str | None = None
    geometry: Geometry
    properties: dict[str, Any] = Field(default_factory=dict)


class FeatureCollection(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[Feature]


# --- Shared pieces -----------------------------------------------------------


class TimedPoint(BaseModel):
    lon: float
    lat: float
    ts: datetime


class Stop(BaseModel):
    id: str
    kind: StopKind
    name: str | None = None
    lon: float
    lat: float
    arrival: datetime
    departure: datetime | None = None
    vehicle_id: str


class Handoff(BaseModel):
    deposit_id: str
    from_vehicle: str
    to_vehicle: str
    ts: datetime
    score: float


class BorderEvent(BaseModel):
    name: str
    lon: float
    lat: float
    ts: datetime
    vehicle_id: str


# --- Dashboard / cases -------------------------------------------------------


class Kpis(BaseModel):
    illegal_ha: float
    open_cases: int
    vehicles_involved: int
    border_crossings: int


class CaseSummary(BaseModel):
    id: str
    title: str
    classification: Classification
    severity: int = Field(ge=0, le=100)
    area_ha: float
    detected_at: datetime
    vehicles: int
    border_crossed: bool
    tamper_flag: bool
    centroid: tuple[float, float]  # lon, lat


class Dashboard(BaseModel):
    run_id: str
    kpis: Kpis
    cases: list[CaseSummary]


class Permit(BaseModel):
    permit_id: str
    emitted_at: datetime
    lon: float
    lat: float
    volume_m3: float


class CaseVehicle(BaseModel):
    vehicle_id: str
    plate: str
    vehicle_class: str
    toll_consistency: float | None  # None: no toll passages to check
    tamper_flag: bool


class Leg(BaseModel):
    vehicle_id: str
    from_node: str
    to_node: str
    dep_ts: datetime
    arr_ts: datetime
    confidence: float
    path: list[TimedPoint]


class CaseDetail(CaseSummary):
    zone: Feature
    coverage: float
    method: str
    permits: list[Permit]
    vehicle_list: list[CaseVehicle]
    journey_confidence: float
    score_breakdown: dict[str, float]


class Journey(BaseModel):
    case_id: str
    confidence: float
    legs: list[Leg]
    stops: list[Stop]
    handoffs: list[Handoff]
    border_events: list[BorderEvent]


# --- Vehicle trace -----------------------------------------------------------


class TollPassage(BaseModel):
    gantry_id: str
    lon: float
    lat: float
    ts: datetime
    matched: bool


class TraceGap(BaseModel):
    start: TimedPoint
    end: TimedPoint


class VehicleTrace(BaseModel):
    vehicle_id: str
    plate: str
    vehicle_class: str
    route: list[TimedPoint]
    stops: list[Stop]
    toll_passages: list[TollPassage]
    gaps: list[TraceGap]
    toll_consistency: float | None  # None: no toll passages to check
    tamper_flag: bool


# --- Runs --------------------------------------------------------------------


class RunRequest(BaseModel):
    aoi: str
    before: str
    after: str
    stages: list[int] | None = None  # aoi "simulated" uses simulated inputs as stage 1


class StageStatus(BaseModel):
    stage: int
    name: str
    status: StageStatusName
    error: str | None = None


class RunStatus(BaseModel):
    id: str
    aoi: str
    before: str
    after: str
    status: RunStatusName
    created_at: datetime
    stages: list[StageStatus]


# --- Cost model (docs/COST_MODEL_PLAN.md) ---------------------------------------------------------

CostTask = Literal["exploitation", "transport"]


class StandInput(BaseModel):
    """Optional APV / stand description; every field missing from the request stays NaN."""

    volume_net_m3: float | None = None
    volume_gross_m3: float | None = None
    apv_area_ha: float | None = None
    volume_per_ha_m3: float | None = None
    share_resinous: float | None = None
    share_beech: float | None = None
    share_oak: float | None = None
    share_other_hardwood: float | None = None
    share_softwood_broadleaf: float | None = None
    share_species_unknown: float | None = None
    dominant_species: str | None = None
    extraction_distance_m: float | None = None
    haul_km: float | None = None
    skidding_distance_class_m: float | None = None
    harvest_year: int | None = None
    ds_code: str | None = None


class CostPredictRequest(BaseModel):
    geometry: Geometry
    tasks: list[CostTask] | None = None  # default: both
    stand: StandInput | None = None


class CostDriver(BaseModel):
    feature: str
    label: str
    impact: float  # RON/m3, signed (P50 minus P50 with the feature at its training median)


class CostTaskPrediction(BaseModel):
    model_id: str
    p10: float
    p50: float
    p90: float
    unit: Literal["RON/m3"] = "RON/m3"
    drivers: list[CostDriver]
    flags: list[str]
    extrapolated_features: list[str] = Field(default_factory=list)


class CostPrediction(BaseModel):
    predictions: dict[str, CostTaskPrediction]
    terrain: dict[str, float | None]
    area_ha: float
    dem_version: str


class CostBatchRequest(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[Feature]
    tasks: list[CostTask] | None = None
    stand: StandInput | None = None


class CostBatchItem(BaseModel):
    id: str | None = None
    index: int
    prediction: CostPrediction | None = None
    error: str | None = None


class CostBatchPrediction(BaseModel):
    items: list[CostBatchItem]


class CostModelSummary(BaseModel):
    model_id: str
    task: CostTask
    dataset_version: str
    created_at: str
    candidate: str
    active: bool
    insufficient_data: bool
    n_train: int
    n_test: int
    mae: float | None = None
    r2: float | None = None
    coverage_p10_p90: float | None = None
    metrics_source: str | None = None  # "test" | "cv"


class CostModelDetail(BaseModel):
    summary: CostModelSummary
    card: dict[str, Any]
    metrics: dict[str, Any]
    plots: list[str]


# --- Comuna search + profit scan (docs/COMUNA_PROFIT_SCAN_PLAN.md) ------------------------------


class ComuneHit(BaseModel):
    name: str
    county: str | None = None
    label: str
    lon: float
    lat: float
    bbox: list[float] | None = None  # [west, south, east, north]


class ScanCellProps(BaseModel):
    """Per-cell inputs; unknown keys are ignored."""

    forest_fraction: float | None = Field(default=None, ge=0, le=1)  # default 1.0
    skid_m: float | None = None  # -> extraction_distance_m
    haul_km: float | None = None  # -> transport distance feature


class ScanFeature(BaseModel):
    type: Literal["Feature"] = "Feature"
    id: str | None = None
    geometry: Geometry
    properties: ScanCellProps = Field(default_factory=ScanCellProps)


class ScanRequest(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[ScanFeature]
    stand: StandInput | None = None


class CostRange(BaseModel):
    p10: float
    p50: float
    p90: float


class ScanAssumptions(BaseModel):
    timber_price_ron_m3: float
    standing_volume_m3_ha: float
    harvest_share: float


class ScanItem(BaseModel):
    id: str | None = None
    exploit: CostRange | None = None
    transport: CostRange | None = None
    profit_ron_m3: CostRange | None = None
    volume_m3: float | None = None
    profit_total_ron: float | None = None
    drivers: list[CostDriver] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    terrain: dict[str, float | None] = Field(default_factory=dict)
    error: str | None = None


class ScanResponse(BaseModel):
    model_ids: dict[str, str | None]
    assumptions: ScanAssumptions
    items: list[ScanItem]

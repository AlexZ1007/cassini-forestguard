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

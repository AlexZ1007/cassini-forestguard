"""Hard-coded mock data (Maramures, Romania). Replace with DuckDB queries later.

All coordinates are WGS84 (lon, lat). Everything here is fictional.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from .schemas import (
    BorderEvent,
    CaseDetail,
    CaseSummary,
    CaseVehicle,
    Dashboard,
    Feature,
    FeatureCollection,
    Geometry,
    Handoff,
    Journey,
    Kpis,
    Leg,
    Permit,
    Stop,
    TimedPoint,
    TollPassage,
    TraceGap,
    VehicleTrace,
)

RUN_ID = "mock-run-001"
T_BEFORE = datetime(2026, 7, 4, tzinfo=UTC)
T_AFTER = datetime(2026, 8, 18, tzinfo=UTC)


def _square(lon: float, lat: float, d: float = 0.004) -> Geometry:
    ring = [
        [lon - d, lat - d],
        [lon + d, lat - d],
        [lon + d, lat + d],
        [lon - d, lat + d],
        [lon - d, lat - d],
    ]
    return Geometry(type="Polygon", coordinates=[ring])


def _path(points: list[tuple[float, float]], start: datetime, hours: float) -> list[TimedPoint]:
    """Timestamped vertices evenly spaced over ``hours``."""
    n = len(points) - 1
    return [
        TimedPoint(lon=lon, lat=lat, ts=start + timedelta(hours=hours * i / n))
        for i, (lon, lat) in enumerate(points)
    ]


def _t(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 8, day, hour, minute, tzinfo=UTC)


# --- Loss areas --------------------------------------------------------------

# (case id, lon, lat, area_ha, classification, coverage, method, confidence)
_ZONES = [
    ("case-001", 23.95, 47.72, 3.4, "illegal", 0.0, "ndvi", 0.91),
    ("case-002", 24.22, 47.66, 1.8, "partial", 0.27, "ndvi+sar", 0.84),
    ("case-003", 23.62, 47.81, 2.6, "illegal", 0.0, "sar", 0.77),
    ("loss-legal-1", 24.40, 47.75, 1.1, "legal", 0.82, "ndvi", 0.88),
]


def _zone_feature(
    zid: str, lon: float, lat: float, ha: float, cls: str, cov: float, method: str, conf: float
) -> Feature:
    return Feature(
        id=zid,
        geometry=_square(lon, lat),
        properties={
            "case_id": zid if zid.startswith("case-") else None,
            "area_ha": ha,
            "classification": cls,
            "coverage": cov,
            "method": method,
            "confidence": conf,
            "t_before": T_BEFORE.isoformat(),
            "t_after": T_AFTER.isoformat(),
        },
    )


LOSS_LAYER = FeatureCollection(features=[_zone_feature(*z) for z in _ZONES])
_ZONE_BY_ID = {f.id: f for f in LOSS_LAYER.features}

# --- Cases -------------------------------------------------------------------

_SUMMARIES = [
    CaseSummary(
        id="case-001",
        title="Illegal cut near Baia Sprie",
        classification="illegal",
        severity=82,
        area_ha=3.4,
        detected_at=_t(18, 6),
        vehicles=2,
        border_crossed=True,
        tamper_flag=False,
        centroid=(23.95, 47.72),
    ),
    CaseSummary(
        id="case-002",
        title="Partial-permit cut near Sapanta",
        classification="partial",
        severity=41,
        area_ha=1.8,
        detected_at=_t(18, 6),
        vehicles=1,
        border_crossed=False,
        tamper_flag=False,
        centroid=(24.22, 47.66),
    ),
    CaseSummary(
        id="case-003",
        title="Illegal cut with tachograph gap",
        classification="illegal",
        severity=65,
        area_ha=2.6,
        detected_at=_t(18, 6),
        vehicles=1,
        border_crossed=False,
        tamper_flag=True,
        centroid=(23.62, 47.81),
    ),
]
_SUMMARY_BY_ID = {c.id: c for c in _SUMMARIES}

DASHBOARD = Dashboard(
    run_id=RUN_ID,
    kpis=Kpis(
        illegal_ha=round(sum(c.area_ha for c in _SUMMARIES if c.classification == "illegal"), 1),
        open_cases=len(_SUMMARIES),
        vehicles_involved=sum(c.vehicles for c in _SUMMARIES),
        border_crossings=sum(1 for c in _SUMMARIES if c.border_crossed),
    ),
    cases=sorted(_SUMMARIES, key=lambda c: -c.severity),
)

_VEHICLES = {
    "TR-101": CaseVehicle(
        vehicle_id="TR-101",
        plate="MM-21-ABC",
        vehicle_class="log_truck",
        toll_consistency=1.0,
        tamper_flag=False,
    ),
    "TR-102": CaseVehicle(
        vehicle_id="TR-102",
        plate="MM-47-XYZ",
        vehicle_class="trailer",
        toll_consistency=0.8,
        tamper_flag=False,
    ),
    "TR-201": CaseVehicle(
        vehicle_id="TR-201",
        plate="MM-09-KLM",
        vehicle_class="log_truck",
        toll_consistency=0.9,
        tamper_flag=False,
    ),
    "TR-301": CaseVehicle(
        vehicle_id="TR-301",
        plate="MM-33-QRS",
        vehicle_class="log_truck",
        toll_consistency=0.5,
        tamper_flag=True,
    ),
}

_CASE_VEHICLES = {
    "case-001": ["TR-101", "TR-102"],
    "case-002": ["TR-201"],
    "case-003": ["TR-301"],
}

_PERMITS = {
    "case-001": [],
    "case-002": [
        Permit(
            permit_id="SUMAL-2026-04412",
            emitted_at=datetime(2026, 7, 1, tzinfo=UTC),
            lon=24.2245,
            lat=47.6615,
            volume_m3=120.0,
        )
    ],
    "case-003": [],
}

_BREAKDOWN = {
    "case-001": {
        "area_ha": 20.0,
        "classification": 20.0,
        "journey_confidence": 22.0,
        "border_crossed": 15.0,
        "tamper_flag": 0.0,
        "unregistered_deposit": 5.0,
    },
    "case-002": {
        "area_ha": 10.0,
        "classification": 10.0,
        "journey_confidence": 16.0,
        "border_crossed": 0.0,
        "tamper_flag": 0.0,
        "unregistered_deposit": 5.0,
    },
    "case-003": {
        "area_ha": 15.0,
        "classification": 20.0,
        "journey_confidence": 20.0,
        "border_crossed": 0.0,
        "tamper_flag": 10.0,
        "unregistered_deposit": 0.0,
    },
}

for _b in _BREAKDOWN.values():
    _b["total"] = sum(_b.values())

_JOURNEY_CONF = {"case-001": 0.74, "case-002": 0.58, "case-003": 0.49}


def case_summaries() -> list[CaseSummary]:
    return sorted(_SUMMARIES, key=lambda c: -c.severity)


def get_case(case_id: str) -> CaseDetail | None:
    summary = _SUMMARY_BY_ID.get(case_id)
    if summary is None:
        return None
    zone = _ZONE_BY_ID[case_id]
    return CaseDetail(
        **summary.model_dump(),
        zone=zone,
        coverage=zone.properties["coverage"],
        method=zone.properties["method"],
        permits=_PERMITS[case_id],
        vehicle_list=[_VEHICLES[v] for v in _CASE_VEHICLES[case_id]],
        journey_confidence=_JOURNEY_CONF[case_id],
        score_breakdown=_BREAKDOWN[case_id],
    )


# --- Journeys and traces -----------------------------------------------------

# Vehicle routes as (lon, lat) vertices.
_ROUTES: dict[str, tuple[datetime, float, list[tuple[float, float]]]] = {
    "TR-101": (_t(19, 5), 4.0, [(23.95, 47.72), (24.00, 47.74), (24.06, 47.77), (24.10, 47.78)]),
    "TR-102": (_t(20, 8), 3.0, [(24.10, 47.78), (24.02, 47.83), (23.95, 47.88), (23.90, 47.90)]),
    "TR-201": (_t(19, 7), 3.0, [(24.22, 47.66), (24.28, 47.69), (24.33, 47.72), (24.36, 47.73)]),
    "TR-301": (_t(19, 6), 5.0, [(23.62, 47.81), (23.70, 47.84), (23.78, 47.85), (23.86, 47.88)]),
}


def _route(vehicle_id: str) -> list[TimedPoint]:
    start, hours, pts = _ROUTES[vehicle_id]
    return _path(pts, start, hours)


_DEPOSIT_1 = ("deposit-01", "Mock deposit Baia Mare", 24.10, 47.78)
_DEPOSIT_2 = ("deposit-02", "Mock deposit Cavnic (unregistered)", 24.36, 47.73)
_DEPOSIT_3 = ("deposit-03", "Mock deposit Tisa (unregistered)", 23.86, 47.88)
_BORDER = ("border-01", "Sighetu Marmatiei (mock)", 23.90, 47.90)


def _stop(
    sid: str, kind: str, name: str, lon: float, lat: float, arr: datetime, mins: int, vehicle: str
) -> Stop:
    return Stop(
        id=sid,
        kind=kind,
        name=name,
        lon=lon,
        lat=lat,
        arrival=arr,
        departure=arr + timedelta(minutes=mins),
        vehicle_id=vehicle,
    )


_STOPS: dict[str, list[Stop]] = {
    "TR-101": [
        _stop("s-101-a", "other", "Loading at cut area", 23.95, 47.72, _t(18, 20), 540, "TR-101"),
        _stop("s-101-b", "deposit", _DEPOSIT_1[1], 24.10, 47.78, _t(19, 9), 240, "TR-101"),
    ],
    "TR-102": [
        _stop("s-102-a", "deposit", _DEPOSIT_1[1], 24.10, 47.78, _t(19, 13), 180, "TR-102"),
        _stop("s-102-b", "border", _BORDER[1], 23.90, 47.90, _t(20, 11), 25, "TR-102"),
    ],
    "TR-201": [
        _stop("s-201-a", "other", "Loading at cut area", 24.22, 47.66, _t(18, 21), 600, "TR-201"),
        _stop("s-201-b", "deposit", _DEPOSIT_2[1], 24.36, 47.73, _t(19, 10), 120, "TR-201"),
    ],
    "TR-301": [
        _stop("s-301-a", "other", "Loading at cut area", 23.62, 47.81, _t(18, 22), 480, "TR-301"),
        _stop("s-301-b", "deposit", _DEPOSIT_3[1], 23.86, 47.88, _t(19, 11), 90, "TR-301"),
    ],
}

_TOLL = {
    "TR-101": [
        TollPassage(gantry_id="G-DN18-07", lon=24.00, lat=47.74, ts=_t(19, 6, 12), matched=True)
    ],
    "TR-102": [
        TollPassage(gantry_id="G-DN18-11", lon=24.02, lat=47.83, ts=_t(20, 9, 20), matched=True),
        TollPassage(gantry_id="G-DN18-13", lon=23.95, lat=47.88, ts=_t(20, 10, 5), matched=False),
    ],
    "TR-201": [
        TollPassage(gantry_id="G-DN17-02", lon=24.28, lat=47.69, ts=_t(19, 8, 2), matched=True)
    ],
    "TR-301": [
        TollPassage(gantry_id="G-DN18-03", lon=23.70, lat=47.84, ts=_t(19, 7, 15), matched=True),
        TollPassage(gantry_id="G-DN18-04", lon=23.78, lat=47.85, ts=_t(19, 8, 40), matched=False),
    ],
}

_GAPS = {
    "TR-301": [
        TraceGap(
            start=TimedPoint(lon=23.70, lat=47.84, ts=_t(19, 7, 0)),
            end=TimedPoint(lon=23.78, lat=47.85, ts=_t(19, 9, 0)),
        )
    ],
}


def get_vehicle_trace(vehicle_id: str) -> VehicleTrace | None:
    veh = _VEHICLES.get(vehicle_id)
    if veh is None:
        return None
    return VehicleTrace(
        vehicle_id=veh.vehicle_id,
        plate=veh.plate,
        vehicle_class=veh.vehicle_class,
        route=_route(vehicle_id),
        stops=_STOPS[vehicle_id],
        toll_passages=_TOLL[vehicle_id],
        gaps=_GAPS.get(vehicle_id, []),
        toll_consistency=veh.toll_consistency,
        tamper_flag=veh.tamper_flag,
    )


_JOURNEY_NODES = {
    "case-001": [
        ("zone:case-001", "deposit:" + _DEPOSIT_1[0]),
        ("deposit:" + _DEPOSIT_1[0], "border:" + _BORDER[0]),
    ],
    "case-002": [("zone:case-002", "deposit:" + _DEPOSIT_2[0])],
    "case-003": [("zone:case-003", "deposit:" + _DEPOSIT_3[0])],
}


def get_journey(case_id: str) -> Journey | None:
    if case_id not in _CASE_VEHICLES:
        return None
    vehicles = _CASE_VEHICLES[case_id]
    legs = []
    stops: list[Stop] = []
    for vid, (frm, to) in zip(vehicles, _JOURNEY_NODES[case_id], strict=True):
        path = _route(vid)
        legs.append(
            Leg(
                vehicle_id=vid,
                from_node=frm,
                to_node=to,
                dep_ts=path[0].ts,
                arr_ts=path[-1].ts,
                confidence=_VEHICLES[vid].toll_consistency * 0.8,
                path=path,
            )
        )
        stops.extend(_STOPS[vid])
    handoffs = []
    border_events = []
    if case_id == "case-001":
        handoffs.append(
            Handoff(
                deposit_id=_DEPOSIT_1[0],
                from_vehicle="TR-101",
                to_vehicle="TR-102",
                ts=_t(19, 13),
                score=0.81,
            )
        )
        border_events.append(
            BorderEvent(
                name=_BORDER[1], lon=_BORDER[2], lat=_BORDER[3], ts=_t(20, 11), vehicle_id="TR-102"
            )
        )
    return Journey(
        case_id=case_id,
        confidence=_JOURNEY_CONF[case_id],
        legs=legs,
        stops=stops,
        handoffs=handoffs,
        border_events=border_events,
    )

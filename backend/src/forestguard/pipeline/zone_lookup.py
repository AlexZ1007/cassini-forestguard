"""Deforestation-zone lookup: stages 2-4 for one loss area at a time.

For every loss area (stage 1 output, or simulated stand-in) this module runs:

1. permit check          P2.1-P2.6  -> legal / partial / illegal, matched permit ids
2. tachograph stops      P3.1-P3.4  -> candidate vehicles and their routes
3. toll validation       P3.5-P3.6  -> toll_consistency, tamper flag
4. stop classification   P4.1       -> deposit / border / other
5. border events         P4.2       -> route x national border: point, time, crossing name
6. hand-offs             P4.3-P4.4  -> vehicles leaving the same deposit within 72 h
7. multi-hop             ARCH 4 s4  -> hand-off vehicles' onward routes get steps 2-6 too,
                                       until a journey would pass MAX_HOPS deposits
8. vehicle registry      D8         -> class / capacity enrichment

Legal zones stop after step 1 (P2.5).  All thresholds, including the hand-off decay and
class weights (P4.4), come from ``config.toml`` (``forestguard.config``).

Routes
------
Every traced vehicle route has a ``route_id`` (``<vehicle_id>@<loading stop start>``) and a
``hop``: 0 for zone candidates (stage 3, ``s3_candidates``), k >= 1 for a vehicle that took
over at a deposit after k vehicle changes (``s4_hops``).  Stops, toll checks, border events
and hand-offs carry the route ids, so stage 5 can chain legs without recomputation.

Data access
-----------
The flow code only depends on the ``Lookups`` protocol; ``StoreLookups`` implements it with
the shared helpers in ``store/duck.py``.  Missing curated tables read as empty (no border
data -> no border stops / events), never as an error.

Conventions: timestamps are naive datetimes holding UTC; geometry in/out of the lookups is
WGS84 (lon, lat); all metric work (buffers, areas, distances) is done in EPSG:3035.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.parquet as pq
import shapely
from shapely import wkt
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from forestguard.config import Settings, Stage3, get_settings
from forestguard.store import duck

# --------------------------------------------------------------------------------------
# Constants that are not (yet) in config.toml
# --------------------------------------------------------------------------------------

METERS_PER_DEGREE = 111_320.0  # only used for the cheap lon/lat bbox prefilter
WORLD_BBOX = (-180.0, -90.0, 180.0, 90.0)

# --------------------------------------------------------------------------------------
# EPSG:3035 (ETRS89-LAEA) projection, GRS80 ellipsoid, Snyder eq. 24-xx
# --------------------------------------------------------------------------------------

_A = 6378137.0
_E2 = 0.00669438002290
_E = math.sqrt(_E2)
_LAT0, _LON0 = math.radians(52.0), math.radians(10.0)
_FE, _FN = 4321000.0, 3210000.0


def _q(phi: float) -> float:
    s = math.sin(phi)
    return (1 - _E2) * (s / (1 - _E2 * s * s) - math.log((1 - _E * s) / (1 + _E * s)) / (2 * _E))


_QP = _q(math.pi / 2)
_Q0 = _q(_LAT0)
_RQ = _A * math.sqrt(_QP / 2)
_B0 = math.asin(_Q0 / _QP)
_D = _A * math.cos(_LAT0) / math.sqrt(1 - _E2 * math.sin(_LAT0) ** 2) / (_RQ * math.cos(_B0))


def to_laea(lon: float, lat: float) -> tuple[float, float]:
    """WGS84 lon/lat (degrees) -> EPSG:3035 x/y (metres)."""
    phi, dlam = math.radians(lat), math.radians(lon) - _LON0
    beta = math.asin(_q(phi) / _QP)
    b = _RQ * math.sqrt(
        2 / (1 + math.sin(_B0) * math.sin(beta) + math.cos(_B0) * math.cos(beta) * math.cos(dlam))
    )
    x = _FE + b * _D * math.cos(beta) * math.sin(dlam)
    y = _FN + (b / _D) * (
        math.cos(_B0) * math.sin(beta) - math.sin(_B0) * math.cos(beta) * math.cos(dlam)
    )
    return x, y


def project_geom(geom: BaseGeometry) -> BaseGeometry:
    """WGS84 shapely geometry -> EPSG:3035 geometry."""

    return shapely.transform(geom, lambda xy: [to_laea(x, y) for x, y in xy])


def bbox_around(geom: BaseGeometry, meters: float) -> tuple[float, float, float, float]:
    """(min_lon, min_lat, max_lon, max_lat) of ``geom`` grown by ``meters`` (cheap prefilter)."""
    x0, y0, x1, y1 = geom.bounds
    dlat = meters / METERS_PER_DEGREE
    dlon = meters / (METERS_PER_DEGREE * math.cos(math.radians(max(abs(y0), abs(y1)))))
    return x0 - dlon, y0 - dlat, x1 + dlon, y1 + dlat


# --------------------------------------------------------------------------------------
# Lookups protocol + temporary DuckDB implementation
# --------------------------------------------------------------------------------------

Row = dict[str, Any]


class Lookups(Protocol):
    """Read access to the curated tables (mirrors the ``store/duck.py`` helpers)."""

    def permits_near(
        self, geom: BaseGeometry, radius_m: float, t_from: datetime, t_to: datetime
    ) -> list[Row]: ...

    def tacho_points_in(
        self,
        bbox: tuple[float, float, float, float],
        t_from: datetime,
        t_to: datetime,
        vehicle_id: str | None = None,
    ) -> list[Row]: ...

    def toll_passages(self, vehicle_id: str, t_from: datetime, t_to: datetime) -> list[Row]: ...

    def deposits_near(self, geom: BaseGeometry, radius_m: float) -> list[Row]: ...

    def vehicle_info(self, vehicle_ids: list[str]) -> list[Row]: ...

    def border_crossings_near(self, geom: BaseGeometry, radius_m: float) -> list[Row]: ...

    def border_geometry(self) -> BaseGeometry | None:
        """National boundary (polygon = country area, or the border line); None if unknown."""
        ...


class StoreLookups:
    """``Lookups`` backed by the shared store helpers in ``forestguard.store.duck``.

    Converts their pyarrow tables to row dicts.  A table that has no curated data (the store
    raises ``LookupError``) reads as empty, so e.g. an AOI without toll data still runs.
    """

    def __init__(self, data_dir: Path | str):
        self.con = duck.connect(Path(data_dir))
        self._border: BaseGeometry | None | bool = False  # False = not loaded yet

    def close(self) -> None:
        self.con.close()

    def _rows(self, fn: Callable[..., pa.Table], *args: Any) -> list[Row]:
        try:
            return fn(self.con, *args).to_pylist()
        except LookupError:
            return []

    def permits_near(self, geom, radius_m, t_from, t_to):
        return self._rows(duck.permits_near, geom, radius_m, t_from, t_to)

    def tacho_points_in(self, bbox, t_from, t_to, vehicle_id=None):
        return self._rows(duck.tacho_points_in, bbox, t_from, t_to, vehicle_id)

    def toll_passages(self, vehicle_id, t_from, t_to):
        return self._rows(duck.toll_passages, vehicle_id, t_from, t_to)

    def deposits_near(self, geom, radius_m):
        return self._rows(duck.deposits_near, geom, radius_m)

    def vehicle_info(self, vehicle_ids):
        return self._rows(duck.vehicle_info, list(vehicle_ids)) if vehicle_ids else []

    def border_crossings_near(self, geom, radius_m):
        return self._rows(duck.border_crossings_near, geom, radius_m)

    def border_geometry(self):
        if self._border is False:  # cached: the boundary is the same for every zone
            geoms = [wkt.loads(r["geom_wkt"]) for r in self._rows(duck.border_geometry)]
            self._border = unary_union(geoms) if geoms else None
        return self._border


# --------------------------------------------------------------------------------------
# Data types
# --------------------------------------------------------------------------------------


@dataclass
class LossArea:
    """One loss area, P1.6 fields (stage 1 output)."""

    loss_id: str
    geom: BaseGeometry  # WGS84 polygon
    area_ha: float
    t_before: datetime
    t_after: datetime
    method: str = "ndvi"
    mean_delta: float = 0.0
    confidence: float = 1.0


@dataclass
class Candidate:
    """P3.7 candidate vehicle (row of s3_candidates)."""

    loss_id: str
    vehicle_id: str
    stop_start: datetime
    stop_end: datetime
    stop_lon: float
    stop_lat: float
    stop_duration_min: float
    route_wkt: str
    route_ts: list[datetime]
    route_start: datetime
    route_end: datetime
    toll_passages: int = 0
    toll_matched: int = 0
    toll_consistency: float | None = None
    tamper_flag: bool = False
    n_gaps: int = 0
    vehicle_class: str | None = None
    capacity_m3: float | None = None
    plate: str | None = None
    country: str | None = None
    route_id: str = ""
    hop: int = 0  # 0 = zone candidate (P3.7); k = after k vehicle changes (hand-off route)
    from_deposit_id: str | None = None  # hop >= 1: deposit where it took over
    from_vehicle_id: str | None = None  # hop >= 1: vehicle it took over from
    deposits_before: int = 0  # deposits on the chain up to and incl. this route's loading stop


@dataclass
class TollCheck:
    """Row of s3_toll_checks: one toll passage ('toll') or one tachograph gap ('gap')."""

    loss_id: str
    vehicle_id: str
    check_type: str
    ts: datetime
    lon: float
    lat: float
    gantry_id: str | None = None
    matched: bool | None = None
    nearest_dist_m: float | None = None
    gap_min: float | None = None
    route_id: str = ""
    hop: int = 0


@dataclass
class StopRow:
    """Row of s4_stops: a stop on a candidate's route (P4.1)."""

    loss_id: str
    vehicle_id: str
    stop_idx: int
    start: datetime
    end: datetime
    duration_min: float
    lon: float
    lat: float
    at_zone: bool
    kind: str  # deposit | border | other
    deposit_id: str | None = None
    deposit_registered: bool | None = None
    deposit_dist_m: float | None = None
    route_id: str = ""
    hop: int = 0
    at_start: bool = False  # the route's loading stop (zone stop for hop 0, deposit for hop >= 1)
    deposit_name: str | None = None
    crossing_id: str | None = None
    crossing_name: str | None = None
    crossing_dist_m: float | None = None


@dataclass
class Handoff:
    """Row of s4_handoffs: a vehicle that left a deposit after the candidate arrived (P4.3-4)."""

    loss_id: str
    deposit_id: str
    from_vehicle_id: str
    arrival_ts: datetime
    to_vehicle_id: str
    departure_ts: datetime
    delta_h: float
    to_vehicle_class: str
    class_weight: float
    score: float
    to_stop_start: datetime | None = None  # start of the next vehicle's stop at the deposit
    hop: int = 1  # hop index of the receiving route
    from_route_id: str = ""
    to_route_id: str = ""


@dataclass
class BorderEvent:
    """Row of s4_border_events: a route crossing the national border (P4.2)."""

    loss_id: str
    route_id: str
    vehicle_id: str
    hop: int
    event_idx: int
    ts: datetime  # interpolated between the two tachograph points around the crossing
    lon: float
    lat: float
    direction: str | None  # exit | enter (None when the border is only a line)
    crossing_id: str | None
    crossing_name: str | None
    crossing_dist_m: float | None


@dataclass
class ZoneReport:
    zone: LossArea
    classification: str  # legal | partial | illegal
    coverage: float
    permit_ids: list[str]
    permits: list[Row] = field(default_factory=list)  # details of ``permit_ids``
    candidates: list[Candidate] = field(default_factory=list)
    hops: list[Candidate] = field(default_factory=list)  # hand-off vehicles' routes
    toll_checks: list[TollCheck] = field(default_factory=list)
    stops: list[StopRow] = field(default_factory=list)
    handoffs: list[Handoff] = field(default_factory=list)
    border_events: list[BorderEvent] = field(default_factory=list)

    @property
    def is_risk_zone(self) -> bool:
        return self.classification != "legal"  # P2.5


@dataclass
class Stop:
    vehicle_id: str
    start: datetime
    end: datetime
    lon: float
    lat: float
    ended_by_move: bool  # False when the data (or a gap) ends the run, i.e. departure unseen


# --------------------------------------------------------------------------------------
# Step 1: permits (P2.1-P2.6)
# --------------------------------------------------------------------------------------


def classify_zone(zone: LossArea, lookups: Lookups, cfg: Settings) -> tuple[str, float, list[Row]]:
    """Return (classification, coverage, permits that touch the zone, ordered by permit_id)."""
    c2 = cfg.stage2
    t_from = zone.t_before - timedelta(days=c2.PERMIT_LOOKBACK_DAYS)  # P2.2
    permits = lookups.permits_near(zone.geom, c2.PERMIT_RADIUS_M, t_from, zone.t_after)

    loss = project_geom(zone.geom)
    circles = [Point(*to_laea(p["lon"], p["lat"])).buffer(c2.PERMIT_RADIUS_M) for p in permits]
    covered = loss.intersection(unary_union(circles)).area if circles else 0.0
    coverage = covered / loss.area  # P2.3
    touching = sorted(
        (p for p, c in zip(permits, circles, strict=True) if c.intersection(loss).area > 0),
        key=lambda p: p["permit_id"],
    )  # P2.6
    details = [
        {k: p.get(k) for k in ("permit_id", "emitted_at", "lon", "lat", "volume_m3")}
        for p in touching
    ]

    if coverage >= c2.LEGAL_COVERAGE_MIN:  # P2.4
        return "legal", coverage, details
    return ("partial" if coverage > 0 else "illegal"), coverage, details


# --------------------------------------------------------------------------------------
# Steps 2-3: stops, candidates, routes (P3.1-P3.4, P3.7)
# --------------------------------------------------------------------------------------


def detect_stops(points: list[Row], c3: Stage3) -> list[Stop]:
    """P3.3: runs of speed < STOP_SPEED_KMH lasting >= STOP_MIN_DURATION_MIN.

    ``points`` must be ordered by (vehicle_id, ts).  A time gap > GAP_MAX_MIN ends a run.
    """
    min_dur = timedelta(minutes=c3.STOP_MIN_DURATION_MIN)
    max_gap = timedelta(minutes=c3.GAP_MAX_MIN)
    by_vehicle: dict[str, list[Row]] = defaultdict(list)
    for p in points:
        by_vehicle[p["vehicle_id"]].append(p)

    stops: list[Stop] = []
    for vid, pts in by_vehicle.items():
        run: list[Row] = []

        def close(by_move: bool, vid=vid, run=run) -> None:
            if run and run[-1]["ts"] - run[0]["ts"] >= min_dur:
                stops.append(
                    Stop(
                        vid,
                        run[0]["ts"],
                        run[-1]["ts"],
                        sum(r["lon"] for r in run) / len(run),
                        sum(r["lat"] for r in run) / len(run),
                        by_move,
                    )
                )
            run.clear()

        for p in pts:
            if run and p["ts"] - run[-1]["ts"] > max_gap:
                close(False)
            if p["speed_kmh"] < c3.STOP_SPEED_KMH:
                run.append(p)
            else:
                close(True)
        close(False)
    stops.sort(key=lambda s: (s.start, s.vehicle_id))
    return stops


def find_zone_stops(zone: LossArea, lookups: Lookups, cfg: Settings) -> list[Stop]:
    """P3.1-P3.2: first stop per vehicle within zone + VEHICLE_MARGIN_M in the search period."""
    c3 = cfg.stage3
    t_to = zone.t_after + timedelta(days=c3.HAUL_GRACE_DAYS)
    bbox = bbox_around(zone.geom, c3.VEHICLE_MARGIN_M)
    points = lookups.tacho_points_in(bbox, zone.t_before, t_to)
    loss = project_geom(zone.geom)
    first: dict[str, Stop] = {}
    for s in detect_stops(points, c3):
        near = loss.distance(Point(*to_laea(s.lon, s.lat))) <= c3.VEHICLE_MARGIN_M
        if near and s.vehicle_id not in first:
            first[s.vehicle_id] = s
    return sorted(first.values(), key=lambda s: (s.start, s.vehicle_id))


def route_id(vehicle_id: str, start: datetime) -> str:
    """Stable id of a traced route: vehicle + start of its loading stop."""
    return f"{vehicle_id}@{start:%Y-%m-%dT%H:%M:%S}"


def build_candidate(zone: LossArea, stop: Stop, route: list[Row]) -> Candidate:
    """P3.4 / P3.7: the route is the vehicle's trace from its loading (zone) stop on."""
    line = (
        LineString([(p["lon"], p["lat"]) for p in route])
        if len(route) > 1
        else Point(route[0]["lon"], route[0]["lat"])
    )
    return Candidate(
        loss_id=zone.loss_id,
        vehicle_id=stop.vehicle_id,
        stop_start=stop.start,
        stop_end=stop.end,
        stop_lon=stop.lon,
        stop_lat=stop.lat,
        stop_duration_min=(stop.end - stop.start).total_seconds() / 60,
        route_wkt=line.wkt,
        route_ts=[p["ts"] for p in route],
        route_start=route[0]["ts"],
        route_end=route[-1]["ts"],
        route_id=route_id(stop.vehicle_id, stop.start),
    )


# --------------------------------------------------------------------------------------
# Step 4: toll validation (P3.5-P3.6)
# --------------------------------------------------------------------------------------


def check_toll(
    cand: Candidate, route: list[Row], lookups: Lookups, cfg: Settings
) -> list[TollCheck]:
    """Match toll passages to the route, find tachograph gaps, set consistency + tamper flag."""
    c3 = cfg.stage3
    window = timedelta(minutes=c3.TOLL_MATCH_MIN)
    horizon_end = cand.route_start + timedelta(days=c3.JOURNEY_HORIZON_DAYS)
    passages = lookups.toll_passages(cand.vehicle_id, cand.route_start, horizon_end)
    xy = [Point(*to_laea(p["lon"], p["lat"])) for p in route]

    checks: list[TollCheck] = []
    for ps in passages:
        near = [pt for p, pt in zip(route, xy, strict=True) if abs(p["ts"] - ps["ts"]) <= window]
        gantry = Point(*to_laea(ps["gantry_lon"], ps["gantry_lat"]))
        dist = None
        if near:
            trace = LineString(near) if len(near) > 1 else near[0]
            dist = trace.distance(gantry)
        checks.append(
            TollCheck(
                cand.loss_id,
                cand.vehicle_id,
                "toll",
                ps["ts"],
                ps["gantry_lon"],
                ps["gantry_lat"],
                gantry_id=ps["gantry_id"],
                matched=dist is not None and dist <= c3.TOLL_MATCH_M,
                nearest_dist_m=dist,
                route_id=cand.route_id,
                hop=cand.hop,
            )
        )  # P3.5

    max_gap = timedelta(minutes=c3.GAP_MAX_MIN)
    for a, b in zip(route, route[1:], strict=False):
        moving = a["speed_kmh"] >= c3.STOP_SPEED_KMH or b["speed_kmh"] >= c3.STOP_SPEED_KMH
        if b["ts"] - a["ts"] > max_gap and moving:
            checks.append(
                TollCheck(
                    cand.loss_id,
                    cand.vehicle_id,
                    "gap",
                    a["ts"],
                    a["lon"],
                    a["lat"],
                    gap_min=(b["ts"] - a["ts"]).total_seconds() / 60,
                    route_id=cand.route_id,
                    hop=cand.hop,
                )
            )  # P3.6

    tolls = [c for c in checks if c.check_type == "toll"]
    cand.toll_passages = len(tolls)
    cand.toll_matched = sum(bool(c.matched) for c in tolls)
    cand.toll_consistency = cand.toll_matched / len(tolls) if tolls else None
    cand.n_gaps = len(checks) - len(tolls)
    cand.tamper_flag = cand.toll_matched < len(tolls) or cand.n_gaps > 0
    return checks


# --------------------------------------------------------------------------------------
# Steps 4-5: stop classification and border events (P4.1, P4.2)
# --------------------------------------------------------------------------------------


def classify_stops(
    zone: LossArea, cand: Candidate, route: list[Row], lookups: Lookups, cfg: Settings
) -> list[StopRow]:
    """P4.1: ``deposit`` within DEPOSIT_MATCH_M of a known deposit, else ``border`` within
    BORDER_MATCH_M of a road border crossing, else ``other``.  A deposit match wins."""
    c4 = cfg.stage4
    rows = []
    for i, s in enumerate(detect_stops(route, cfg.stage3)):
        here = Point(s.lon, s.lat)
        near = lookups.deposits_near(here, c4.DEPOSIT_MATCH_M)
        dep = near[0] if near else None
        crossing = None
        if dep is None:
            crossing = next(iter(lookups.border_crossings_near(here, c4.BORDER_MATCH_M)), None)
        at_start = s.start == cand.stop_start
        rows.append(
            StopRow(
                zone.loss_id,
                cand.vehicle_id,
                i,
                s.start,
                s.end,
                (s.end - s.start).total_seconds() / 60,
                s.lon,
                s.lat,
                at_zone=at_start and cand.hop == 0,
                kind="deposit" if dep else ("border" if crossing else "other"),
                deposit_id=dep["deposit_id"] if dep else None,
                deposit_registered=bool(dep["registered"]) if dep else None,
                deposit_dist_m=dep["distance_m"] if dep else None,
                route_id=cand.route_id,
                hop=cand.hop,
                at_start=at_start,
                deposit_name=dep["name"] if dep else None,
                crossing_id=crossing["crossing_id"] if crossing else None,
                crossing_name=crossing["name"] if crossing else None,
                crossing_dist_m=crossing["distance_m"] if crossing else None,
            )
        )
    return rows


def border_parts(border: BaseGeometry) -> tuple[BaseGeometry, BaseGeometry | None]:
    """(border line, country area or None): a polygonal border is the country area."""
    if isinstance(border, Polygon | MultiPolygon):
        return border.boundary, border
    return border, None


def crossing_points(route: list[Row], line: BaseGeometry) -> list[tuple[int, float, float, float]]:
    """Where the route polyline crosses ``line``: (segment index i, frac, lon, lat).

    ``frac`` in [0, 1] is the position along segment route[i] -> route[i + 1] (lon/lat
    units), used to interpolate the crossing time.  A crossing on a shared vertex counts once.
    """
    if len(route) < 2:
        return []
    coords = [(p["lon"], p["lat"]) for p in route]
    if not LineString(coords).intersects(line):
        return []
    segs = shapely.linestrings([[a, b] for a, b in zip(coords, coords[1:], strict=False)])
    out, seen = [], set()
    for i in shapely.intersects(segs, line).nonzero()[0]:
        seg = segs[i]
        for x, y in shapely.get_coordinates(seg.intersection(line)):
            key = (round(x, 7), round(y, 7))
            if key in seen:
                continue
            seen.add(key)
            frac = Point(coords[i]).distance(Point(x, y)) / seg.length if seg.length else 0.0
            out.append((int(i), frac, float(x), float(y)))
    return out


def find_border_events(
    zone: LossArea, cand: Candidate, route: list[Row], lookups: Lookups, cfg: Settings
) -> list[BorderEvent]:
    """P4.2: intersect the route with the national border.

    Time is interpolated linearly between the two tachograph points around the crossing;
    the name is the nearest road border crossing within BORDER_NAME_SEARCH_M (else None).
    No border data -> no events.
    """
    border = lookups.border_geometry()
    if border is None or border.is_empty:
        return []
    line, area = border_parts(border)
    events = []
    for n, (i, frac, x, y) in enumerate(crossing_points(route, line)):
        a, b = route[i], route[i + 1]
        ts = a["ts"] + (b["ts"] - a["ts"]) * frac
        direction = None
        if area is not None:
            direction = "exit" if area.covers(Point(a["lon"], a["lat"])) else "enter"
        near = lookups.border_crossings_near(Point(x, y), cfg.stage4.BORDER_NAME_SEARCH_M)
        c = near[0] if near else None
        events.append(
            BorderEvent(
                zone.loss_id,
                cand.route_id,
                cand.vehicle_id,
                cand.hop,
                n,
                ts.replace(microsecond=0),
                round(x, 6),
                round(y, 6),
                direction,
                c["crossing_id"] if c else None,
                c["name"] if c else None,
                c["distance_m"] if c else None,
            )
        )
    return events


# --------------------------------------------------------------------------------------
# Step 6: hand-offs (P4.3-P4.4)
# --------------------------------------------------------------------------------------


def find_handoffs(
    zone: LossArea,
    stop: StopRow,
    lookups: Lookups,
    cfg: Settings,
    vehicle_classes: Callable[[list[str]], dict[str, str]],
) -> list[Handoff]:
    """P4.3-P4.4: other vehicles leaving the deposit in [arrival, arrival + HANDOFF_WINDOW_H]."""
    c3, c4 = cfg.stage3, cfg.stage4
    window = timedelta(hours=c4.HANDOFF_WINDOW_H)
    slack = timedelta(minutes=c3.GAP_MAX_MIN)  # see departures at the edge
    found = lookups.deposits_near(Point(stop.lon, stop.lat), c4.DEPOSIT_MATCH_M)
    if not found:
        return []
    dep = Point(found[0]["lon"], found[0]["lat"])  # matched deposit, not the noisy stop centroid
    dep_xy = Point(*to_laea(dep.x, dep.y))
    # search wider than the match radius so that the first moving point after a departure is
    # inside the box; otherwise a departing vehicle looks like one that is still parked
    points = lookups.tacho_points_in(
        bbox_around(dep, c3.VEHICLE_MARGIN_M), stop.start, stop.start + window + slack
    )

    leaving = [
        s
        for s in detect_stops(points, c3)
        if s.vehicle_id != stop.vehicle_id
        and s.ended_by_move  # the departure was actually seen
        and stop.start <= s.end <= stop.start + window
        and dep_xy.distance(Point(*to_laea(s.lon, s.lat))) <= c4.DEPOSIT_MATCH_M
    ]
    classes = vehicle_classes([s.vehicle_id for s in leaving])
    out = []
    for s in leaving:
        delta_h = (s.end - stop.start).total_seconds() / 3600
        cls = classes.get(s.vehicle_id, "other")
        weights = c4.class_weights
        weight = weights.get(cls, weights.get("other", 0.0))
        out.append(
            Handoff(
                zone.loss_id,
                stop.deposit_id or "",
                stop.vehicle_id,
                stop.start,
                s.vehicle_id,
                s.end,
                delta_h,
                cls,
                weight,
                math.exp(-delta_h / c4.HANDOFF_DECAY_H) * weight,
                to_stop_start=s.start,
                to_route_id=route_id(s.vehicle_id, s.start),
            )
        )
    return sorted(out, key=lambda h: (-h.score, h.to_vehicle_id))


# --------------------------------------------------------------------------------------
# One zone
# --------------------------------------------------------------------------------------


def trace_route(
    report: ZoneReport, stop: Stop, lookups: Lookups, cfg: Settings, hop: int = 0
) -> tuple[Candidate, list[StopRow]]:
    """Stage-3/4 treatment of one vehicle from its loading ``stop``: route (P3.4), toll
    validation (P3.5-P3.6), stop classification (P4.1) and border events (P4.2).

    Appends toll checks, stops and border events to ``report`` and returns the route and its
    stops.  Used for zone candidates (hop 0) and for hand-off vehicles (hop >= 1).
    """
    zone = report.zone
    horizon = timedelta(days=cfg.stage3.JOURNEY_HORIZON_DAYS)
    route = lookups.tacho_points_in(
        WORLD_BBOX, stop.start, stop.start + horizon, vehicle_id=stop.vehicle_id
    )
    cand = build_candidate(zone, stop, route)
    cand.hop = hop
    report.toll_checks += check_toll(cand, route, lookups, cfg)
    stops = classify_stops(zone, cand, route, lookups, cfg)
    report.stops += stops
    report.border_events += find_border_events(zone, cand, route, lookups, cfg)
    return cand, stops


Frontier = list[tuple[Candidate, StopRow, int]]  # (route, deposit stop, deposits so far)


def handoff_frontier(cand: Candidate, stops: list[StopRow], max_deposits: int) -> Frontier:
    """Deposit stops of a route (not its loading stop) where a hand-off can still extend a
    journey without passing more than ``max_deposits`` deposits (MAX_HOPS, P5.2)."""
    out, n = [], cand.deposits_before
    for s in stops:
        if s.kind != "deposit" or s.at_start:
            continue
        n += 1
        if n < max_deposits:
            out.append((cand, s, n))
    return out


def follow_handoffs(
    report: ZoneReport,
    frontier: Frontier,
    lookups: Lookups,
    cfg: Settings,
    classes: Callable[[list[str]], dict[str, str]],
) -> None:
    """P4.3 + ARCHITECTURE section 4, stage 4 step 3: breadth-first over hand-offs.

    For every deposit stop on the frontier, find the vehicles leaving that deposit (P4.3),
    trace their onward routes like stage-3 routes (``trace_route``) and put their own
    deposit stops on the next frontier.  A route is traced once even if several hand-offs
    lead to it.  Terminates because every hop adds a deposit and ``handoff_frontier`` caps
    the deposit count at MAX_HOPS.
    """
    seen = {c.route_id for c in report.candidates}
    while frontier:
        nxt: Frontier = []
        for cand, stop, n_deposits in frontier:
            for h in find_handoffs(report.zone, stop, lookups, cfg, classes):
                h.hop, h.from_route_id = cand.hop + 1, cand.route_id
                report.handoffs.append(h)
                if h.to_route_id in seen:
                    continue
                seen.add(h.to_route_id)
                assert h.to_stop_start is not None
                loading = Stop(
                    h.to_vehicle_id, h.to_stop_start, h.departure_ts, stop.lon, stop.lat, True
                )
                hop_cand, hop_stops = trace_route(report, loading, lookups, cfg, h.hop)
                hop_cand.from_deposit_id = h.deposit_id
                hop_cand.from_vehicle_id = h.from_vehicle_id
                hop_cand.deposits_before = n_deposits
                if hop_stops and hop_stops[0].at_start:  # loading stop centroid, not deposit
                    hop_cand.stop_lon, hop_cand.stop_lat = hop_stops[0].lon, hop_stops[0].lat
                report.hops.append(hop_cand)
                nxt += handoff_frontier(hop_cand, hop_stops, cfg.stage5.MAX_HOPS)
        frontier = nxt


def lookup_zone(zone: LossArea, lookups: Lookups, cfg: Settings | None = None) -> ZoneReport:
    """Stages 2-4 for one loss area: permit check, vehicle search, toll validation, stop
    mapping, border events and multi-hop hand-offs (P2.x, P3.x, P4.1-P4.4)."""
    cfg = cfg or get_settings()
    classification, coverage, permits = classify_zone(zone, lookups, cfg)
    report = ZoneReport(
        zone, classification, coverage, [p["permit_id"] for p in permits], permits=permits
    )
    if not report.is_risk_zone:
        return report  # legal: stop after step 1

    frontier: Frontier = []
    for stop in find_zone_stops(zone, lookups, cfg):
        cand, stops = trace_route(report, stop, lookups, cfg, hop=0)
        report.candidates.append(cand)
        frontier += handoff_frontier(cand, stops, cfg.stage5.MAX_HOPS)

    # vehicle registry (D8), cached per zone
    info: dict[str, Row] = {}

    def vehicles(ids: list[str]) -> dict[str, Row]:
        missing = sorted({i for i in ids if i not in info})
        if missing:
            info.update({r["vehicle_id"]: r for r in lookups.vehicle_info(missing)})
        return info

    def classes(ids: list[str]) -> dict[str, str]:
        return {i: v["class"] for i, v in vehicles(ids).items()}

    follow_handoffs(report, frontier, lookups, cfg, classes)

    routes = report.candidates + report.hops
    vehicles([c.vehicle_id for c in routes])
    for c in routes:
        v = info.get(c.vehicle_id, {})
        c.vehicle_class, c.capacity_m3 = v.get("class"), v.get("capacity_m3")
        c.plate, c.country = v.get("plate"), v.get("country")
    return report


# --------------------------------------------------------------------------------------
# All zones + output files (ARCHITECTURE section 3)
# --------------------------------------------------------------------------------------

_TS = pa.timestamp("us")

LOSS_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("geom_wkt", pa.string()),
        ("area_ha", pa.float64()),
        ("t_before", _TS),
        ("t_after", _TS),
        ("method", pa.string()),
        ("mean_delta", pa.float64()),
        ("confidence", pa.float64()),
    ]
)  # P1.6

_PERMIT_STRUCT = pa.struct(
    [
        ("permit_id", pa.string()),
        ("emitted_at", _TS),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("volume_m3", pa.float64()),
    ]
)

_ZONE_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("classification", pa.string()),
        ("coverage", pa.float64()),
        ("permit_ids", pa.list_(pa.string())),
        ("n_permits", pa.int64()),
        ("permits", pa.list_(_PERMIT_STRUCT)),
        ("area_ha", pa.float64()),
        ("t_before", _TS),
        ("t_after", _TS),
        ("method", pa.string()),
        ("mean_delta", pa.float64()),
        ("confidence", pa.float64()),
        ("geom_wkt", pa.string()),
    ]
)  # P2.6 (+ P1.6 fields carried along)

_CANDIDATE_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("vehicle_id", pa.string()),
        ("stop_start", _TS),
        ("stop_end", _TS),
        ("stop_lon", pa.float64()),
        ("stop_lat", pa.float64()),
        ("stop_duration_min", pa.float64()),
        ("route_wkt", pa.string()),
        ("route_ts", pa.list_(_TS)),
        ("route_start", _TS),
        ("route_end", _TS),
        ("toll_passages", pa.int64()),
        ("toll_matched", pa.int64()),
        ("toll_consistency", pa.float64()),
        ("tamper_flag", pa.bool_()),
        ("n_gaps", pa.int64()),
        ("vehicle_class", pa.string()),
        ("capacity_m3", pa.float64()),
        ("plate", pa.string()),
        ("country", pa.string()),
        ("route_id", pa.string()),
        ("hop", pa.int64()),
        ("from_deposit_id", pa.string()),
        ("from_vehicle_id", pa.string()),
        ("deposits_before", pa.int64()),
    ]
)  # P3.7 (+ route ids for stage 5); s4_hops has the same columns

_TOLL_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("vehicle_id", pa.string()),
        ("check_type", pa.string()),
        ("ts", _TS),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("gantry_id", pa.string()),
        ("matched", pa.bool_()),
        ("nearest_dist_m", pa.float64()),
        ("gap_min", pa.float64()),
        ("route_id", pa.string()),
        ("hop", pa.int64()),
    ]
)

_STOP_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("vehicle_id", pa.string()),
        ("stop_idx", pa.int64()),
        ("start", _TS),
        ("end", _TS),
        ("duration_min", pa.float64()),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("at_zone", pa.bool_()),
        ("kind", pa.string()),
        ("deposit_id", pa.string()),
        ("deposit_registered", pa.bool_()),
        ("deposit_dist_m", pa.float64()),
        ("route_id", pa.string()),
        ("hop", pa.int64()),
        ("at_start", pa.bool_()),
        ("deposit_name", pa.string()),
        ("crossing_id", pa.string()),
        ("crossing_name", pa.string()),
        ("crossing_dist_m", pa.float64()),
    ]
)

_HANDOFF_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("deposit_id", pa.string()),
        ("from_vehicle_id", pa.string()),
        ("arrival_ts", _TS),
        ("to_vehicle_id", pa.string()),
        ("departure_ts", _TS),
        ("delta_h", pa.float64()),
        ("to_vehicle_class", pa.string()),
        ("class_weight", pa.float64()),
        ("score", pa.float64()),
        ("to_stop_start", _TS),
        ("hop", pa.int64()),
        ("from_route_id", pa.string()),
        ("to_route_id", pa.string()),
    ]
)

_BORDER_EVENT_SCHEMA = pa.schema(
    [
        ("loss_id", pa.string()),
        ("route_id", pa.string()),
        ("vehicle_id", pa.string()),
        ("hop", pa.int64()),
        ("event_idx", pa.int64()),
        ("ts", _TS),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("direction", pa.string()),
        ("crossing_id", pa.string()),
        ("crossing_name", pa.string()),
        ("crossing_dist_m", pa.float64()),
    ]
)  # P4.2


def _write(path: Path, schema: pa.Schema, rows: list[dict]) -> None:
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)


def _zone_row(r: ZoneReport) -> dict:
    z = r.zone
    return {
        "loss_id": z.loss_id,
        "classification": r.classification,
        "coverage": r.coverage,
        "permit_ids": r.permit_ids,
        "n_permits": len(r.permit_ids),
        "permits": r.permits,
        "area_ha": z.area_ha,
        "t_before": z.t_before,
        "t_after": z.t_after,
        "method": z.method,
        "mean_delta": z.mean_delta,
        "confidence": z.confidence,
        "geom_wkt": z.geom.wkt,
    }


def write_loss_areas(zones: list[LossArea], path: Path) -> None:
    """Write loss areas in the stage-1 layout (``s1_loss_areas.parquet``, WKT geometry)."""
    rows = []
    for z in zones:
        row = {f.name: getattr(z, f.name) for f in fields(z) if f.name != "geom"}
        rows.append({**row, "geom_wkt": z.geom.wkt})
    _write(path, LOSS_SCHEMA, rows)


def read_loss_areas(path: Path) -> list[LossArea]:
    rows = pq.read_table(path).to_pylist()
    return [
        LossArea(**{k: v for k, v in r.items() if k != "geom_wkt"}, geom=wkt.loads(r["geom_wkt"]))
        for r in rows
    ]


def lookup_all(
    data_dir: Path | str,
    run_dir: Path | str,
    zones: list[LossArea] | None = None,
    cfg: Settings | None = None,
    lookups: Lookups | None = None,
) -> list[ZoneReport]:
    """Run ``lookup_zone`` over all loss areas and write the stage 2-4 files to ``run_dir``.

    Loss areas default to ``<run_dir>/s1_loss_areas.parquet`` (stage 1 output).  Files:

    - ``s2_risk_zones.parquet``   illegal + partial zones only (P2.5), with permit ids
    - ``s2_classified.parquet``   every zone incl. legal ones (kept visible on the map, F2.c)
    - ``s3_candidates.parquet``   zone candidates (hop 0), P3.7
    - ``s3_toll_checks.parquet``  toll / gap checks of every traced route (all hops)
    - ``s4_hops.parquet``         hand-off vehicles' onward routes (hop >= 1), same columns
    - ``s4_stops.parquet``        classified stops of every traced route, P4.1
    - ``s4_border_events.parquet`` route x national border crossings, P4.2
    - ``s4_handoffs.parquet``     hand-offs, P4.3-P4.4
    """
    cfg = cfg or get_settings()
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    if zones is None:
        zones = read_loss_areas(run_dir / "s1_loss_areas.parquet")
    owned = lookups is None
    lookups = lookups or StoreLookups(data_dir)
    try:
        reports = [lookup_zone(z, lookups, cfg) for z in sorted(zones, key=lambda z: z.loss_id)]
    finally:
        if owned:
            lookups.close()  # type: ignore[attr-defined]

    _write(run_dir / "s2_classified.parquet", _ZONE_SCHEMA, [_zone_row(r) for r in reports])
    _write(
        run_dir / "s2_risk_zones.parquet",
        _ZONE_SCHEMA,
        [_zone_row(r) for r in reports if r.is_risk_zone],
    )
    for name, schema, attr in [
        ("s3_candidates", _CANDIDATE_SCHEMA, "candidates"),
        ("s3_toll_checks", _TOLL_SCHEMA, "toll_checks"),
        ("s4_hops", _CANDIDATE_SCHEMA, "hops"),
        ("s4_stops", _STOP_SCHEMA, "stops"),
        ("s4_border_events", _BORDER_EVENT_SCHEMA, "border_events"),
        ("s4_handoffs", _HANDOFF_SCHEMA, "handoffs"),
    ]:
        rows = [asdict(x) for r in reports for x in getattr(r, attr)]
        _write(run_dir / f"{name}.parquet", schema, rows)
    return reports

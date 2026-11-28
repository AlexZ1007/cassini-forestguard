"""Stage 5: journey graph, journeys, cases and severity scoring [P5.1-P5.6].

Reads only run-folder files written by stages 2-4 (``s2_risk_zones``, ``s3_candidates``,
``s4_hops``, ``s4_stops``, ``s4_border_events``, ``s4_handoffs``) and writes
``s5_journeys.parquet`` and ``s5_cases.parquet``, so it can be re-run alone [B2].

Graph (P5.1)
------------
Nodes are ``zone:<loss_id>``, ``deposit:<deposit_id>`` and ``border:<crossing_id>``
(``border:unnamed`` when no road crossing is near the border event).  Edges are vehicle
legs: one traced route (stage 3/4) is cut into legs at its node stops.  A route starts at its
loading stop (the zone stop for hop 0, the hand-off deposit for hop >= 1) and each leg runs
to the next deposit stop, or to the border, where the route ends.  A leg ends at the border at
the first border event (P4.2) before the next deposit stop, else at the first border stop
(P4.1).  Every leg keeps vehicle_id, dep_ts (end of the stop it leaves), arr_ts (arrival at
the next node) and its timed path.

Search (P5.2)
-------------
Depth-first from every zone over legs with ``dep_ts >= arr_ts`` of the previous leg.  After
a leg arriving at a deposit the journey continues with either the same route's next leg
(the vehicle drives on) or the first leg of a route that took over there, but only through a
recorded stage-4 hand-off (``s4_handoffs``: same arrival, same deposit).  Expansion stops at
a border node, when the journey has passed ``MAX_HOPS`` deposits, or when no extension keeps
the journey confidence >= ``MIN_JOURNEY_CONF``; each such maximal path is one journey.

Edge confidence (P5.3)
----------------------
``(w1*stop_duration_score + w2*toll_score + w3*handoff_score) / (w1 + w2 + w3)`` with the
``[stage5.edge_weights]`` weights, each sub-score in [0, 1]:

- ``stop_duration_score`` = min(duration of the stop the leg leaves / STOP_DURATION_FULL_MIN,
  1): the stop at the zone for the first leg, the loading / deposit stop otherwise.
- ``toll_score`` = the route's ``toll_consistency`` (P3.5); ``TOLL_CONSISTENCY_MISSING`` when
  the vehicle had no toll passage (no evidence either way).
- ``handoff_score`` = the P4.4 hand-off score (time decay x class weight) when the leg starts
  with a hand-off; for a leg with no hand-off (the first leg from the zone, or the same
  vehicle driving on) the class weight alone (timber-capable vehicle, P4.4).

Journey confidence = product of edge confidences.  Tamper flags do not enter it (P5.3); they
raise the case severity instead.

Cases and severity (P5.4-P5.5)
------------------------------
One case per risk zone (also when no journey was found) with its top ``TOP_N_JOURNEYS``
journeys.  Severity = sum over factors of ``100 * weight / sum(weights) * value``, values in
[0, 1]: ``area_ha`` = min(area / SEVERITY_AREA_HA_CAP, 1); ``classification`` from
``[stage5.classification_scores]``; ``journey_confidence`` of the best journey (0 if none);
``border_crossed``, ``tamper_flag`` (any case vehicle), ``unregistered_deposit`` (any deposit on
the top journeys) as 0/1.  The points per factor are rounded to integers with the
largest-remainder method so that ``score_breakdown`` sums exactly to ``severity``.

Everything is sorted explicitly, so the same inputs and config give identical files (P5.6).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
from shapely import wkt

from forestguard.config import Settings, Stage5, get_settings

Row = dict[str, Any]

FACTORS = (
    "area_ha",
    "classification",
    "journey_confidence",
    "border_crossed",
    "tamper_flag",
    "unregistered_deposit",
)  # P5.5, same names as [stage5.severity_weights]

# --------------------------------------------------------------------------------------
# Inputs
# --------------------------------------------------------------------------------------

REQUIRED = ("s2_risk_zones",)
OPTIONAL = ("s3_candidates", "s4_hops", "s4_stops", "s4_border_events", "s4_handoffs")


def load_run(run_dir: Path) -> dict[str, list[Row]]:
    """Stage 2-4 run files as row lists; optional files that are missing read as empty."""
    out: dict[str, list[Row]] = {}
    for name in REQUIRED + OPTIONAL:
        path = run_dir / f"{name}.parquet"
        if not path.exists():
            if name in REQUIRED:
                raise FileNotFoundError(f"{path} missing: run stage 2 first")
            out[name] = []
            continue
        out[name] = pq.read_table(path).to_pylist()
    return out


def node_id(kind: str, ref: str | None) -> str:
    return f"{kind}:{ref or 'unnamed'}"


# --------------------------------------------------------------------------------------
# Legs (graph edges, P5.1)
# --------------------------------------------------------------------------------------


@dataclass
class Leg:
    """One vehicle leg between two nodes, cut from one traced route."""

    loss_id: str
    route_id: str
    vehicle_id: str
    hop: int
    route_leg: int  # index of the leg on its route
    from_node: str
    to_node: str
    to_kind: str  # deposit | border
    dep_ts: datetime
    arr_ts: datetime
    stop_duration_score: float
    toll_consistency: float | None
    toll_score: float
    class_weight: float
    end_deposit_registered: bool | None
    stops: list[Row]
    border_events: list[Row]
    path: list[Row]


def _route_points(route: Row) -> list[Row]:
    geom = wkt.loads(route["route_wkt"])
    coords = list(geom.coords)
    return [
        {"lon": x, "lat": y, "ts": ts} for (x, y), ts in zip(coords, route["route_ts"], strict=True)
    ]


def _stop_struct(s: Row) -> Row:
    """s4_stops row -> API ``Stop`` (+ evidence ids)."""
    return {
        "id": f"{s['route_id']}#{s['stop_idx']}",
        "kind": s["kind"],
        "name": s["deposit_name"] or s["crossing_name"],
        "lon": s["lon"],
        "lat": s["lat"],
        "arrival": s["start"],
        "departure": s["end"],
        "vehicle_id": s["vehicle_id"],
        "deposit_id": s["deposit_id"],
        "deposit_registered": s["deposit_registered"],
        "crossing_id": s["crossing_id"],
        "at_start": s["at_start"],
    }


def _event_struct(e: Row) -> Row:
    """s4_border_events row -> API ``BorderEvent`` (+ evidence ids)."""
    return {
        "name": e["crossing_name"],
        "crossing_id": e["crossing_id"],
        "lon": e["lon"],
        "lat": e["lat"],
        "ts": e["ts"],
        "vehicle_id": e["vehicle_id"],
        "direction": e["direction"],
    }


def _next_border(
    later: list[Row], events: list[Row], dep_ts: datetime, limit: datetime | None
) -> tuple[datetime, str, Row | None] | None:
    """First border arrival after ``dep_ts`` and before ``limit``: (ts, node, event or None).

    A border event (the route really crosses, P4.2) wins over a border stop (P4.1)."""
    before = (lambda t: t < limit) if limit else (lambda t: True)
    evt = next((e for e in events if e["ts"] >= dep_ts and before(e["ts"])), None)
    if evt:
        return evt["ts"], node_id("border", evt["crossing_id"]), evt
    bstop = next((s for s in later if s["kind"] == "border" and before(s["start"])), None)
    if bstop:
        return bstop["start"], node_id("border", bstop["crossing_id"]), None
    return None


def build_legs(route: Row, stops: list[Row], events: list[Row], cfg: Settings) -> list[Leg]:
    """Cut one route into legs at deposit stops; the route ends at the first border."""
    stops = sorted(stops, key=lambda s: s["stop_idx"])
    events = sorted(events, key=lambda e: (e["ts"], e["event_idx"]))
    if not stops or not stops[0]["at_start"]:
        return []
    start = stops[0]
    if route["hop"] == 0:
        from_node = node_id("zone", route["loss_id"])
    elif start["kind"] == "deposit":
        from_node = node_id("deposit", start["deposit_id"])
    else:
        return []
    points = _route_points(route)
    legs: list[Leg] = []
    while True:
        later = [s for s in stops if s["start"] > start["start"]]
        nd = next((s for s in later if s["kind"] == "deposit"), None)
        border = _next_border(later, events, start["end"], nd["start"] if nd else None)
        if border:
            arr_ts, to_node, evt = border
            legs.append(_leg(route, cfg, len(legs), from_node, to_node, "border", start, arr_ts,
                             None, stops, events, points, evt))  # fmt: skip
            break
        if nd is None:
            break
        to_node = node_id("deposit", nd["deposit_id"])
        legs.append(_leg(route, cfg, len(legs), from_node, to_node, "deposit", start,
                         nd["start"], nd, stops, events, points, None))  # fmt: skip
        start, from_node = nd, to_node
    return legs


def _leg(
    route: Row,
    cfg: Settings,
    idx: int,
    from_node: str,
    to_node: str,
    to_kind: str,
    start: Row,
    arr_ts: datetime,
    end_stop: Row | None,
    stops: list[Row],
    events: list[Row],
    points: list[Row],
    end_event: Row | None,
) -> Leg:
    c5, weights = cfg.stage5, cfg.stage4.class_weights
    dep_ts = start["end"]
    path = [p for p in points if dep_ts <= p["ts"] <= arr_ts]
    if end_event and (not path or path[-1]["ts"] < end_event["ts"]):
        path.append({"lon": end_event["lon"], "lat": end_event["lat"], "ts": end_event["ts"]})
    toll = route["toll_consistency"]
    return Leg(
        loss_id=route["loss_id"],
        route_id=route["route_id"],
        vehicle_id=route["vehicle_id"],
        hop=route["hop"],
        route_leg=idx,
        from_node=from_node,
        to_node=to_node,
        to_kind=to_kind,
        dep_ts=dep_ts,
        arr_ts=arr_ts,
        stop_duration_score=min(start["duration_min"] / c5.STOP_DURATION_FULL_MIN, 1.0),
        toll_consistency=toll,
        toll_score=c5.TOLL_CONSISTENCY_MISSING if toll is None else toll,
        class_weight=weights.get(route["vehicle_class"] or "other", weights.get("other", 0.0)),
        end_deposit_registered=end_stop["deposit_registered"] if end_stop else None,
        stops=[_stop_struct(s) for s in stops if start["start"] <= s["start"] <= arr_ts],
        border_events=[_event_struct(e) for e in events if dep_ts <= e["ts"] <= arr_ts],
        path=path,
    )


# --------------------------------------------------------------------------------------
# Graph + search (P5.1-P5.3)
# --------------------------------------------------------------------------------------


@dataclass
class Step:
    leg: Leg
    confidence: float  # edge confidence (P5.3)
    handoff_score: float
    handoff: Row | None  # s4_handoffs row when the leg starts with a vehicle change


@dataclass
class JourneyPath:
    steps: list[Step]
    confidence: float  # product of edge confidences (P5.3)

    @property
    def legs(self) -> list[Leg]:
        return [s.leg for s in self.steps]

    @property
    def nodes(self) -> list[str]:
        return [self.steps[0].leg.from_node] + [s.leg.to_node for s in self.steps]

    @property
    def ends_at(self) -> str:
        return self.steps[-1].leg.to_kind

    @property
    def n_deposits(self) -> int:
        return sum(s.leg.to_kind == "deposit" for s in self.steps)

    def sort_key(self) -> tuple:
        ids = tuple((s.leg.route_id, s.leg.route_leg) for s in self.steps)
        return (-round(self.confidence, 12), -len(self.steps), ids)


def edge_confidence(leg: Leg, handoff_score: float, c5: Stage5) -> float:
    """P5.3: weighted mean of the three sub-scores (weights normalised to sum 1)."""
    w = c5.edge_weights
    total = w.stop_duration + w.toll_consistency + w.handoff
    score = (
        w.stop_duration * leg.stop_duration_score
        + w.toll_consistency * leg.toll_score
        + w.handoff * handoff_score
    )
    return score / total if total else 0.0


@dataclass
class JourneyGraph:
    """P5.1 directed multigraph of one zone: nodes = zone / deposits / borders, edges = legs."""

    zone_node: str
    legs: list[Leg] = field(default_factory=list)
    handoffs: dict[tuple[str, datetime], list[Row]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.by_route: dict[str, list[Leg]] = defaultdict(list)
        for leg in sorted(self.legs, key=lambda g: (g.route_id, g.route_leg)):
            self.by_route[leg.route_id].append(leg)

    @property
    def nodes(self) -> list[str]:
        return sorted({n for g in self.legs for n in (g.from_node, g.to_node)})

    def start_legs(self) -> list[Leg]:
        return [g for g in self.legs if g.from_node == self.zone_node and g.route_leg == 0]

    def successors(self, leg: Leg) -> list[tuple[Leg, float, Row | None]]:
        """Legs that can follow ``leg``: (leg, handoff_score, hand-off row or None)."""
        if leg.to_kind != "deposit":
            return []
        out: list[tuple[Leg, float, Row | None]] = []
        own = self.by_route[leg.route_id]
        if leg.route_leg + 1 < len(own):  # same vehicle drives on: no hand-off
            nxt = own[leg.route_leg + 1]
            out.append((nxt, nxt.class_weight, None))
        for h in self.handoffs.get((leg.route_id, leg.arr_ts), []):
            first = self.by_route.get(h["to_route_id"])
            if first and first[0].from_node == leg.to_node:
                out.append((first[0], h["score"], h))
        return out


def build_graph(zone: Row, tables: dict[str, list[Row]], cfg: Settings) -> JourneyGraph:
    lid = zone["loss_id"]
    stops: dict[str, list[Row]] = defaultdict(list)
    events: dict[str, list[Row]] = defaultdict(list)
    for s in tables["s4_stops"]:
        if s["loss_id"] == lid:
            stops[s["route_id"]].append(s)
    for e in tables["s4_border_events"]:
        if e["loss_id"] == lid:
            events[e["route_id"]].append(e)
    legs = []
    for r in tables["s3_candidates"] + tables["s4_hops"]:
        if r["loss_id"] == lid:
            legs += build_legs(r, stops[r["route_id"]], events[r["route_id"]], cfg)
    handoffs: dict[tuple[str, datetime], list[Row]] = defaultdict(list)
    for h in sorted(tables["s4_handoffs"], key=lambda h: (-h["score"], h["to_route_id"])):
        if h["loss_id"] == lid:
            handoffs[(h["from_route_id"], h["arrival_ts"])].append(h)
    return JourneyGraph(node_id("zone", lid), legs, dict(handoffs))


def search_journeys(graph: JourneyGraph, c5: Stage5) -> list[JourneyPath]:
    """P5.2: DFS from the zone, time moving forward; returns all maximal journeys, best first."""
    found: list[JourneyPath] = []

    def extend(steps: list[Step], conf: float) -> None:
        last = steps[-1].leg
        done = last.to_kind == "border" or sum(s.leg.to_kind == "deposit" for s in steps) >= (
            c5.MAX_HOPS
        )
        nxt = []
        if not done:
            for leg, hs, h in graph.successors(last):
                if leg.dep_ts < last.arr_ts or any(s.leg is leg for s in steps):
                    continue  # time must move forward; no leg twice
                c = edge_confidence(leg, hs, c5)
                if conf * c >= c5.MIN_JOURNEY_CONF:
                    nxt.append(Step(leg, c, hs, h))
        if not nxt:
            found.append(JourneyPath(list(steps), conf))
            return
        for step in nxt:
            extend(steps + [step], conf * step.confidence)

    for leg in graph.start_legs():
        c = edge_confidence(leg, leg.class_weight, c5)
        if c >= c5.MIN_JOURNEY_CONF:
            extend([Step(leg, c, leg.class_weight, None)], c)
    return sorted(found, key=JourneyPath.sort_key)


# --------------------------------------------------------------------------------------
# Cases + severity (P5.4-P5.5)
# --------------------------------------------------------------------------------------


def factor_values(zone: Row, journeys: list[JourneyPath], tamper: bool, c5: Stage5) -> dict:
    """P5.5 factor values, each in [0, 1]."""
    return {
        "area_ha": min(zone["area_ha"] / c5.SEVERITY_AREA_HA_CAP, 1.0),
        "classification": c5.classification_scores.get(zone["classification"], 0.0),
        "journey_confidence": journeys[0].confidence if journeys else 0.0,
        "border_crossed": float(any(j.ends_at == "border" for j in journeys)),
        "tamper_flag": float(tamper),
        "unregistered_deposit": float(
            any(g.end_deposit_registered is False for j in journeys for g in j.legs)
        ),
    }


def severity_points(values: dict[str, float], c5: Stage5) -> tuple[int, dict[str, float]]:
    """Severity 0-100 and integer points per factor that sum exactly to it.

    raw_f = 100 * w_f / sum(w) * value_f; severity = round(sum raw); points = floor(raw_f)
    plus one point for the factors with the largest remainders until the sum matches.
    """
    w = c5.severity_weights.model_dump()
    total_w = sum(w[f] for f in FACTORS) or 1.0
    raw = {f: 100.0 * w[f] / total_w * values[f] for f in FACTORS}
    severity = min(100, max(0, round(sum(raw.values()))))
    points = {f: math.floor(raw[f]) for f in FACTORS}
    by_remainder = sorted(FACTORS, key=lambda f: (-(raw[f] - points[f]), FACTORS.index(f)))
    for f in by_remainder[: severity - sum(points.values())]:
        points[f] += 1
    return severity, {f: float(points[f]) for f in FACTORS}


def _vehicle_struct(r: Row, role: str) -> Row:
    return {
        "vehicle_id": r["vehicle_id"],
        "plate": r["plate"],
        "vehicle_class": r["vehicle_class"],
        "toll_consistency": r["toll_consistency"],
        "tamper_flag": r["tamper_flag"],
        "role": role,
        "hop": r["hop"],
        "route_id": r["route_id"],
    }


def case_vehicles(zone: Row, journeys: list[JourneyPath], tables: dict) -> list[Row]:
    """Zone candidates (role ``candidate``) + hand-off vehicles on the top journeys."""
    lid = zone["loss_id"]
    routes = {r["route_id"]: r for r in tables["s3_candidates"] + tables["s4_hops"]}
    out: dict[str, Row] = {}
    for r in sorted(tables["s3_candidates"], key=lambda r: (r["vehicle_id"], r["route_id"])):
        if r["loss_id"] == lid:
            out.setdefault(r["vehicle_id"], _vehicle_struct(r, "candidate"))
    for j in journeys:
        for g in j.legs:
            if g.vehicle_id not in out:
                out[g.vehicle_id] = _vehicle_struct(routes[g.route_id], "handoff")
    return list(out.values())


def case_id(loss_id: str) -> str:
    return f"CASE-{loss_id}"


def case_title(zone: Row, best: JourneyPath | None) -> str:
    title = f"{zone['classification'].capitalize()} cut {zone['loss_id']}"
    if best is None:
        return f"{title}, no vehicle traced"
    last = best.legs[-1]
    if best.ends_at == "border":
        name = next((e["name"] for e in last.border_events if e["name"]), None)
        name = name or next((s["name"] for s in last.stops if s["kind"] == "border"), None)
        return f"{title} -> border at {name or 'unnamed crossing'}"
    name = next((s["name"] for s in last.stops if s["arrival"] == last.arr_ts), None)
    return f"{title} -> deposit {name or last.to_node.split(':', 1)[1]}"


def build_case(zone: Row, journeys: list[JourneyPath], tables: dict, cfg: Settings) -> Row:
    """One s5_cases row (P5.4-P5.5)."""
    c5 = cfg.stage5
    vehicles = case_vehicles(zone, journeys, tables)
    tamper = any(v["tamper_flag"] for v in vehicles)
    values = factor_values(zone, journeys, tamper, c5)
    severity, breakdown = severity_points(values, c5)
    geom = wkt.loads(zone["geom_wkt"])
    borders = {(g.route_id, g.to_node) for j in journeys for g in j.legs if g.to_kind == "border"}
    deposits = sorted(
        {g.to_node.split(":", 1)[1] for j in journeys for g in j.legs if g.to_kind == "deposit"}
    )
    cid = case_id(zone["loss_id"])
    return {
        "case_id": cid,
        "loss_id": zone["loss_id"],
        "title": case_title(zone, journeys[0] if journeys else None),
        "classification": zone["classification"],
        "severity": severity,
        "area_ha": zone["area_ha"],
        "detected_at": zone["t_after"],
        "centroid_lon": geom.centroid.x,
        "centroid_lat": geom.centroid.y,
        "coverage": zone["coverage"],
        "method": zone["method"],
        "t_before": zone["t_before"],
        "t_after": zone["t_after"],
        "permit_ids": zone["permit_ids"],
        "permits": zone.get("permits") or [],
        "geom_wkt": zone["geom_wkt"],
        "n_candidates": sum(v["role"] == "candidate" for v in vehicles),
        "n_vehicles": len(vehicles),
        "vehicle_ids": [v["vehicle_id"] for v in vehicles],
        "vehicles": vehicles,
        "n_journeys": len(journeys),
        "best_journey_id": f"{cid}-J1" if journeys else None,
        "journey_confidence": values["journey_confidence"],
        "border_crossed": bool(values["border_crossed"]),
        "n_border_crossings": len(borders),
        "tamper_flag": tamper,
        "unregistered_deposit": bool(values["unregistered_deposit"]),
        "deposit_ids": deposits,
        "score_breakdown": json.dumps(breakdown),
        "score_factors": json.dumps(
            {f: {"value": values[f], "weight": getattr(c5.severity_weights, f)} for f in FACTORS}
        ),
    }


def journey_rows(cid: str, journeys: list[JourneyPath]) -> list[Row]:
    """s5_journeys rows: one per leg, journey-level columns repeated (P5.1-P5.4)."""
    rows = []
    for rank, j in enumerate(journeys, start=1):
        for i, step in enumerate(j.steps):
            g, h = step.leg, step.handoff
            rows.append(
                {
                    "case_id": cid,
                    "loss_id": g.loss_id,
                    "journey_id": f"{cid}-J{rank}",
                    "journey_rank": rank,
                    "journey_confidence": j.confidence,
                    "n_legs": len(j.steps),
                    "n_deposits": j.n_deposits,
                    "ends_at": j.ends_at,
                    "end_node": j.nodes[-1],
                    "leg_idx": i,
                    "vehicle_id": g.vehicle_id,
                    "route_id": g.route_id,
                    "hop": g.hop,
                    "from_node": g.from_node,
                    "to_node": g.to_node,
                    "dep_ts": g.dep_ts,
                    "arr_ts": g.arr_ts,
                    "confidence": step.confidence,
                    "stop_duration_score": g.stop_duration_score,
                    "toll_consistency": g.toll_consistency,
                    "toll_score": g.toll_score,
                    "handoff_score": step.handoff_score,
                    "handoff": None
                    if h is None
                    else {
                        "deposit_id": h["deposit_id"],
                        "from_vehicle": h["from_vehicle_id"],
                        "to_vehicle": h["to_vehicle_id"],
                        "ts": h["departure_ts"],
                        "arrival_ts": h["arrival_ts"],
                        "delta_h": h["delta_h"],
                        "score": h["score"],
                    },
                    "stops": g.stops,
                    "border_events": g.border_events,
                    "path": g.path,
                }
            )
    return rows


# --------------------------------------------------------------------------------------
# Output files
# --------------------------------------------------------------------------------------

_TS = pa.timestamp("us")
_STOP = pa.struct(
    [
        ("id", pa.string()),
        ("kind", pa.string()),
        ("name", pa.string()),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("arrival", _TS),
        ("departure", _TS),
        ("vehicle_id", pa.string()),
        ("deposit_id", pa.string()),
        ("deposit_registered", pa.bool_()),
        ("crossing_id", pa.string()),
        ("at_start", pa.bool_()),
    ]
)
_HANDOFF = pa.struct(
    [
        ("deposit_id", pa.string()),
        ("from_vehicle", pa.string()),
        ("to_vehicle", pa.string()),
        ("ts", _TS),
        ("arrival_ts", _TS),
        ("delta_h", pa.float64()),
        ("score", pa.float64()),
    ]
)
_EVENT = pa.struct(
    [
        ("name", pa.string()),
        ("crossing_id", pa.string()),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("ts", _TS),
        ("vehicle_id", pa.string()),
        ("direction", pa.string()),
    ]
)
_POINT = pa.struct([("lon", pa.float64()), ("lat", pa.float64()), ("ts", _TS)])

JOURNEY_SCHEMA = pa.schema(
    [
        ("case_id", pa.string()),
        ("loss_id", pa.string()),
        ("journey_id", pa.string()),
        ("journey_rank", pa.int64()),
        ("journey_confidence", pa.float64()),
        ("n_legs", pa.int64()),
        ("n_deposits", pa.int64()),
        ("ends_at", pa.string()),
        ("end_node", pa.string()),
        ("leg_idx", pa.int64()),
        ("vehicle_id", pa.string()),
        ("route_id", pa.string()),
        ("hop", pa.int64()),
        ("from_node", pa.string()),
        ("to_node", pa.string()),
        ("dep_ts", _TS),
        ("arr_ts", _TS),
        ("confidence", pa.float64()),
        ("stop_duration_score", pa.float64()),
        ("toll_consistency", pa.float64()),
        ("toll_score", pa.float64()),
        ("handoff_score", pa.float64()),
        ("handoff", _HANDOFF),
        ("stops", pa.list_(_STOP)),
        ("border_events", pa.list_(_EVENT)),
        ("path", pa.list_(_POINT)),
    ]
)

_PERMIT = pa.struct(
    [
        ("permit_id", pa.string()),
        ("emitted_at", _TS),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("volume_m3", pa.float64()),
    ]
)
_VEHICLE = pa.struct(
    [
        ("vehicle_id", pa.string()),
        ("plate", pa.string()),
        ("vehicle_class", pa.string()),
        ("toll_consistency", pa.float64()),
        ("tamper_flag", pa.bool_()),
        ("role", pa.string()),
        ("hop", pa.int64()),
        ("route_id", pa.string()),
    ]
)

CASE_SCHEMA = pa.schema(
    [
        ("case_id", pa.string()),
        ("loss_id", pa.string()),
        ("title", pa.string()),
        ("classification", pa.string()),
        ("severity", pa.int64()),
        ("area_ha", pa.float64()),
        ("detected_at", _TS),
        ("centroid_lon", pa.float64()),
        ("centroid_lat", pa.float64()),
        ("coverage", pa.float64()),
        ("method", pa.string()),
        ("t_before", _TS),
        ("t_after", _TS),
        ("permit_ids", pa.list_(pa.string())),
        ("permits", pa.list_(_PERMIT)),
        ("geom_wkt", pa.string()),
        ("n_candidates", pa.int64()),
        ("n_vehicles", pa.int64()),
        ("vehicle_ids", pa.list_(pa.string())),
        ("vehicles", pa.list_(_VEHICLE)),
        ("n_journeys", pa.int64()),
        ("best_journey_id", pa.string()),
        ("journey_confidence", pa.float64()),
        ("border_crossed", pa.bool_()),
        ("n_border_crossings", pa.int64()),
        ("tamper_flag", pa.bool_()),
        ("unregistered_deposit", pa.bool_()),
        ("deposit_ids", pa.list_(pa.string())),
        ("score_breakdown", pa.string()),
        ("score_factors", pa.string()),
    ]
)


def compute(run_dir: Path, cfg: Settings | None = None) -> tuple[list[Row], list[Row]]:
    """Cases and journey rows for every risk zone in ``run_dir`` (P5.1-P5.6)."""
    cfg = cfg or get_settings()
    tables = load_run(Path(run_dir))
    cases, journeys = [], []
    for zone in sorted(tables["s2_risk_zones"], key=lambda z: z["loss_id"]):
        if zone["classification"] == "legal":
            continue  # P2.5: defensive, s2_risk_zones holds risk zones only
        graph = build_graph(zone, tables, cfg)
        top = search_journeys(graph, cfg.stage5)[: cfg.stage5.TOP_N_JOURNEYS]  # P5.4
        case = build_case(zone, top, tables, cfg)
        cases.append(case)
        journeys += journey_rows(case["case_id"], top)
    cases.sort(key=lambda c: (-c["severity"], c["case_id"]))
    return cases, journeys


def run(run_dir: Path, data_dir: Path | None = None) -> None:
    """Write ``s5_journeys.parquet`` and ``s5_cases.parquet``; ``data_dir`` is not needed."""
    run_dir = Path(run_dir)
    cases, journeys = compute(run_dir)
    pq.write_table(pa.Table.from_pylist(journeys, schema=JOURNEY_SCHEMA),
                   run_dir / "s5_journeys.parquet")  # fmt: skip
    pq.write_table(pa.Table.from_pylist(cases, schema=CASE_SCHEMA), run_dir / "s5_cases.parquet")

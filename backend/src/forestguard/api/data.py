"""Read API responses from a pipeline run folder [B4-B6, N3].

The active run is ``FORESTGUARD_RUN_DIR`` if set, else the newest folder under
``<data_dir>/runs`` that has stage 5 output (``s5_cases.parquet``).  ``data_dir`` is
``FORESTGUARD_DATA_DIR`` or ``backend/data``.  When there is no run yet, the routes fall back
to the mock data in ``fixtures`` (``load_run`` returns ``None``).

Run files are small (one AOI), so each run is read once into memory and cached until its
``s5_cases.parquet`` changes.  Column mapping: see docs/tables.md (run files section).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
from shapely import wkt
from shapely.geometry import mapping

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

Row = dict[str, Any]


def data_dir() -> Path:
    env = os.environ.get("FORESTGUARD_DATA_DIR")
    return Path(env) if env else Path(__file__).resolve().parents[3] / "data"


def runs_dir() -> Path:
    return data_dir() / "runs"


def find_run_dir(run_id: str | None = None) -> Path | None:
    """The run folder to serve: ``run_id`` under runs/, the env override, or the newest one."""
    if run_id:
        d = runs_dir() / run_id
        return d if (d / "s5_cases.parquet").exists() else None
    env = os.environ.get("FORESTGUARD_RUN_DIR")
    if env:
        return Path(env) if (Path(env) / "s5_cases.parquet").exists() else None
    if not runs_dir().exists():
        return None
    done = [d for d in runs_dir().iterdir() if (d / "s5_cases.parquet").exists()]
    return max(done, key=lambda d: (d / "s5_cases.parquet").stat().st_mtime, default=None)


def load_run(run_id: str | None = None) -> RunData | None:
    d = find_run_dir(run_id)
    if d is None:
        return None
    return _load(str(d), (d / "s5_cases.parquet").stat().st_mtime_ns)


@lru_cache(maxsize=8)
def _load(run_dir: str, _mtime: int) -> RunData:
    return RunData.read(Path(run_dir))


def _rows(run_dir: Path, name: str) -> list[Row]:
    path = run_dir / f"{name}.parquet"
    return pq.read_table(path).to_pylist() if path.exists() else []


def _feature(fid: str, geom_wkt: str, props: Row) -> Feature:
    g = mapping(wkt.loads(geom_wkt))
    return Feature(
        id=fid, geometry=Geometry(type=g["type"], coordinates=g["coordinates"]), properties=props
    )


def _route_points(route: Row) -> list[TimedPoint]:
    coords = list(wkt.loads(route["route_wkt"]).coords)
    return [
        TimedPoint(lon=x, lat=y, ts=t) for (x, y), t in zip(coords, route["route_ts"], strict=False)
    ]


@dataclass
class RunData:
    run_id: str
    cases: list[Row]
    journeys: list[Row]
    classified: list[Row]
    routes: list[Row]  # s3_candidates + s4_hops
    stops: list[Row]
    toll_checks: list[Row]
    _case_by_id: dict[str, Row] = field(default_factory=dict)

    @classmethod
    def read(cls, run_dir: Path) -> RunData:
        cases = _rows(run_dir, "s5_cases")
        return cls(
            run_id=run_dir.name,
            cases=sorted(cases, key=lambda c: (-c["severity"], c["case_id"])),
            journeys=_rows(run_dir, "s5_journeys"),
            classified=_rows(run_dir, "s2_classified"),
            routes=_rows(run_dir, "s3_candidates") + _rows(run_dir, "s4_hops"),
            stops=_rows(run_dir, "s4_stops"),
            toll_checks=_rows(run_dir, "s3_toll_checks"),
            _case_by_id={c["case_id"]: c for c in cases},
        )

    # --- dashboard / cases (B4, B5) -------------------------------------------------------

    def _summary(self, c: Row) -> CaseSummary:
        return CaseSummary(
            id=c["case_id"],
            title=c["title"],
            classification=c["classification"],
            severity=c["severity"],
            area_ha=c["area_ha"],
            detected_at=c["detected_at"],
            vehicles=c["n_vehicles"],
            border_crossed=c["border_crossed"],
            tamper_flag=c["tamper_flag"],
            centroid=(c["centroid_lon"], c["centroid_lat"]),
        )

    def case_summaries(self) -> list[CaseSummary]:
        return [self._summary(c) for c in self.cases]

    def dashboard(self) -> Dashboard:
        vehicles = {v for c in self.cases for v in c["vehicle_ids"]}
        kpis = Kpis(
            illegal_ha=round(
                sum(c["area_ha"] for c in self.cases if c["classification"] == "illegal"), 2
            ),
            open_cases=len(self.cases),
            vehicles_involved=len(vehicles),
            border_crossings=sum(c["n_border_crossings"] for c in self.cases),
        )
        return Dashboard(run_id=self.run_id, kpis=kpis, cases=self.case_summaries())

    def get_case(self, case_id: str) -> CaseDetail | None:
        c = self._case_by_id.get(case_id)
        if c is None:
            return None
        breakdown = json.loads(c["score_breakdown"])
        return CaseDetail(
            **self._summary(c).model_dump(),
            zone=_feature(c["loss_id"], c["geom_wkt"], {"case_id": case_id}),
            coverage=c["coverage"],
            method=c["method"],
            permits=[Permit(**p) for p in c["permits"]],
            vehicle_list=[
                CaseVehicle(
                    vehicle_id=v["vehicle_id"],
                    plate=v["plate"] or "",
                    vehicle_class=v["vehicle_class"] or "other",
                    toll_consistency=v["toll_consistency"],
                    tamper_flag=v["tamper_flag"],
                )
                for v in c["vehicles"]
            ],
            journey_confidence=c["journey_confidence"] or 0.0,
            score_breakdown={**breakdown, "total": float(c["severity"])},
        )

    def get_journey(self, case_id: str) -> Journey | None:
        """The case's best journey (P5.4 rank 1); an empty journey when none was traced."""
        c = self._case_by_id.get(case_id)
        if c is None:
            return None
        legs = sorted(
            (j for j in self.journeys if j["journey_id"] == c["best_journey_id"]),
            key=lambda j: j["leg_idx"],
        )
        return Journey(
            case_id=case_id,
            confidence=c["journey_confidence"] or 0.0,
            legs=[
                Leg(
                    vehicle_id=j["vehicle_id"],
                    from_node=j["from_node"],
                    to_node=j["to_node"],
                    dep_ts=j["dep_ts"],
                    arr_ts=j["arr_ts"],
                    confidence=j["confidence"],
                    path=[TimedPoint(**p) for p in j["path"]],
                )
                for j in legs
            ],
            stops=[_stop(s) for j in legs for s in j["stops"]],
            handoffs=[
                Handoff(
                    deposit_id=h["deposit_id"],
                    from_vehicle=h["from_vehicle"],
                    to_vehicle=h["to_vehicle"],
                    ts=h["ts"],
                    score=h["score"],
                )
                for j in legs
                if (h := j["handoff"])
            ],
            border_events=[
                BorderEvent(
                    name=b["name"] or b["crossing_id"] or "border",
                    lon=b["lon"],
                    lat=b["lat"],
                    ts=b["ts"],
                    vehicle_id=b["vehicle_id"],
                )
                for j in legs
                for b in j["border_events"]
            ],
        )

    # --- map layers (B6) -----------------------------------------------------------------

    def loss_layer(self) -> FeatureCollection:
        case_of = {c["loss_id"]: c["case_id"] for c in self.cases}
        return FeatureCollection(
            features=[
                _feature(
                    z["loss_id"],
                    z["geom_wkt"],
                    {
                        "case_id": case_of.get(z["loss_id"]),
                        "area_ha": z["area_ha"],
                        "classification": z["classification"],
                        "coverage": z["coverage"],
                        "method": z["method"],
                        "confidence": z["confidence"],
                        "t_before": z["t_before"].isoformat(),
                        "t_after": z["t_after"].isoformat(),
                    },
                )
                for z in self.classified
            ]
        )

    # --- single vehicle (F3) -------------------------------------------------------------

    def vehicle_trace(self, vehicle_id: str) -> VehicleTrace | None:
        routes = {r["route_id"]: r for r in self.routes if r["vehicle_id"] == vehicle_id}
        if not routes:
            return None
        ordered = sorted(routes.values(), key=lambda r: r["route_start"])
        points = sorted(
            {(p.ts, p.lon, p.lat): p for r in ordered for p in _route_points(r)}.values(),
            key=lambda p: p.ts,
        )
        stops = {
            (s["start"], s["route_id"]): s
            for s in self.stops
            if s["vehicle_id"] == vehicle_id and s["route_id"] in routes
        }
        checks = {
            (c["check_type"], c["ts"], c["gantry_id"]): c
            for c in self.toll_checks
            if c["vehicle_id"] == vehicle_id and c["route_id"] in routes
        }
        tolls = sorted(
            (c for c in checks.values() if c["check_type"] == "toll"), key=lambda c: c["ts"]
        )
        gaps = sorted(
            (c for c in checks.values() if c["check_type"] == "gap"), key=lambda c: c["ts"]
        )
        matched = sum(bool(t["matched"]) for t in tolls)
        first = ordered[0]
        return VehicleTrace(
            vehicle_id=vehicle_id,
            plate=first["plate"] or "",
            vehicle_class=first["vehicle_class"] or "other",
            route=points,
            stops=[
                Stop(
                    id=f"{vehicle_id}-{i}",
                    kind=s["kind"],
                    name=s["deposit_name"] or s["crossing_name"] or s["deposit_id"],
                    lon=s["lon"],
                    lat=s["lat"],
                    arrival=s["start"],
                    departure=s["end"],
                    vehicle_id=vehicle_id,
                )
                for i, s in enumerate(sorted(stops.values(), key=lambda s: s["start"]))
            ],
            toll_passages=[
                TollPassage(
                    gantry_id=t["gantry_id"],
                    lon=t["lon"],
                    lat=t["lat"],
                    ts=t["ts"],
                    matched=bool(t["matched"]),
                )
                for t in tolls
            ],
            gaps=[_gap(g, points) for g in gaps],
            toll_consistency=matched / len(tolls) if tolls else None,
            tamper_flag=any(r["tamper_flag"] for r in ordered),
        )


def _stop(s: Row) -> Stop:
    return Stop(
        id=s["id"],
        kind=s["kind"],
        name=s["name"],
        lon=s["lon"],
        lat=s["lat"],
        arrival=s["arrival"],
        departure=s["departure"],
        vehicle_id=s["vehicle_id"],
    )


def _gap(g: Row, points: list[TimedPoint]) -> TraceGap:
    """A tachograph gap (P3.6): last point before it, first point after it."""
    start = TimedPoint(lon=g["lon"], lat=g["lat"], ts=g["ts"])
    end_ts: datetime = g["ts"] + timedelta(minutes=g["gap_min"] or 0)
    after = next((p for p in points if p.ts >= end_ts), start)
    return TraceGap(start=start, end=after)

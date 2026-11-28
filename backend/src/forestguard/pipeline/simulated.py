"""Seeded simulated inputs for the zone-lookup process (stand-in for stage 1 + synthetic data).

``simulate(data_dir, run_dir, seed)`` writes, in Maramures (lon 23.5-25.0, lat 47.4-48.0):

- ``<run_dir>/s1_loss_areas.parquet``     five loss areas (P1.6 fields), stand-in for stage 1
- ``<data_dir>/curated/tachograph/day=*/`` D3, ``curated/toll/day=*/`` D4
- ``<data_dir>/curated/sumal_permits.parquet`` D5, ``deposits.parquet`` D6, ``vehicles.parquet`` D8
- ``<data_dir>/curated/borders.parquet``, ``border_crossings.parquet`` D7: a simplified
  Romania polygon whose northern edge follows the Ukraine border at lat ~47.95-47.99, and two
  road crossings (C-01 Sighetu Marmatiei - Solotvyno, C-02 Campulung la Tisa - Hyzha)

and returns the known answers (``expected.json``, also written to ``<data_dir>/expected.json``).
Planted scenarios mirror D-S3:

    LA-001  (a) illegal   cut -> V-A1 -> deposit D-001 -> V-A2 (truck) / V-A3 (van) hand-offs;
                          V-A2 drives on, stops at customs C-01 and crosses into Ukraine
    LA-002  (b) partial   cut -> V-B1 -> unregistered deposit D-002
    LA-003  (c) illegal   cut -> V-C1, tachograph gap hides a toll gantry -> tamper flag
    LA-004      legal     fully covered by one permit; a legal haul stops there (no search)
    LA-005      illegal   nobody stopped (decoys: stop 4.5 km away, 10 min stop)

The seed only drives GPS / speed noise; scenario timing and positions are fixed, so the
expected answers never depend on it (P5.6).  Tables use the same layout as the curated
output of ``ingest/convert.py`` (see docs/tables.md): permits and deposits are GeoParquet
with a ``geom`` point and, for deposits, a ``footprint`` geometry column.
"""

from __future__ import annotations

import json
import math
import random
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq
from shapely.geometry import Polygon, box

from forestguard.pipeline.zone_lookup import (
    LossArea,
    project_geom,
    write_loss_areas,
)

T_BEFORE = datetime(2025, 6, 1)
T_AFTER = datetime(2025, 6, 15)
INTERVAL_S = 60
M_PER_DEG = 111_320.0

# --- places (lon, lat) -----------------------------------------------------------------
ZA, ZB, ZC, ZD, ZE = (
    (24.300, 47.650),
    (24.600, 47.550),
    (23.800, 47.550),
    (24.000, 47.800),
    (
        24.800,
        47.900,
    ),
)
DEP_A, DEP_B, DEP_C = (24.360, 47.600), (24.700, 47.520), (23.700, 47.500)
D1, D2, D3, D4 = (24.100, 47.720), (24.450, 47.500), (24.000, 47.620), (24.950, 47.600)
CROSSINGS = [  # crossing_id, name, lon, lat (just south of the border line)
    ("C-01", "Sighetu Marmatiei - Solotvyno", 23.890, 47.950),
    ("C-02", "Campulung la Tisa - Hyzha", 23.620, 47.960),
]
CUSTOMS = (23.890, 47.948)  # ~220 m from C-01: V-A2's border stop
UKRAINE = (23.885, 47.975)  # beyond the border line (lat ~47.955 at lon 23.89)
# simplified Romania outline: crude box, northern edge = Maramures / Ukraine border
ROMANIA = Polygon(
    [
        (20.30, 43.70), (29.70, 43.70), (29.70, 48.25), (25.50, 47.990), (25.10, 47.985),
        (24.40, 47.970), (23.90, 47.955), (23.40, 47.970), (22.90, 47.980), (20.30, 46.20),
    ]
)  # fmt: skip
OFFSET = 0.0004  # ~30 m: vehicles park next to, not on, the deposit point

# (width, height) of each loss polygon in degrees
SIZE = {
    "LA-001": (0.0030, 0.0018),
    "LA-002": (0.0030, 0.0018),
    "LA-003": (0.0030, 0.0018),
    "LA-004": (0.0017, 0.0011),
    "LA-005": (0.0030, 0.0018),
}
CENTERS = {"LA-001": ZA, "LA-002": ZB, "LA-003": ZC, "LA-004": ZD, "LA-005": ZE}

VEHICLES = {  # vehicle_id: (class, capacity_m3, country)
    "V-A1": ("log_truck", 28.0, "RO"),
    "V-A2": ("log_truck", 30.0, "RO"),
    "V-A3": ("van", 3.0, "RO"),
    "V-A4": ("log_truck", 28.0, "RO"),
    "V-A5": ("trailer", 34.0, "RO"),
    "V-B1": ("log_truck", 26.0, "RO"),
    "V-B2": ("trailer", 34.0, "RO"),
    "V-C1": ("trailer", 36.0, "RO"),
    "V-C2": ("log_truck", 28.0, "RO"),
    "V-D1": ("log_truck", 28.0, "RO"),
    "V-E1": ("log_truck", 28.0, "RO"),
    "V-E2": ("van", 3.0, "RO"),
    "V-G1": ("trailer", 34.0, "RO"),
    "V-G2": ("other", 10.0, "HU"),
}


# --- track builder ---------------------------------------------------------------------
class Track:
    """One vehicle's tachograph points, built from ``stop`` / ``drive`` steps."""

    def __init__(self, vid: str, rng: random.Random, t0: datetime, pos: tuple[float, float]):
        self.vid, self.rng, self.t, self.pos = vid, rng, t0, pos
        self.heading = 0.0
        self.points: list[dict] = []

    def _emit(self, speed: float) -> dict:
        self.t += timedelta(seconds=INTERVAL_S)
        noise = lambda: self.rng.uniform(-0.00005, 0.00005)  # noqa: E731  (~5 m GPS noise)
        p = {
            "vehicle_id": self.vid,
            "ts": self.t,
            "lon": round(self.pos[0] + noise(), 6),
            "lat": round(self.pos[1] + noise(), 6),
            "speed_kmh": round(speed, 1),
            "heading": round(self.heading, 1),
            "driver_card_id": f"DC-{self.vid}",
            "activity": "drive" if speed >= 3 else "rest",
        }
        self.points.append(p)
        return p

    def stop(self, minutes: float) -> Track:
        for _ in range(int(minutes * 60 // INTERVAL_S)):
            self._emit(self.rng.uniform(0.0, 1.5))
        return self

    def drive(self, dest: tuple[float, float], kmh: float) -> list[dict]:
        x0, y0 = self.pos
        dx = (dest[0] - x0) * math.cos(math.radians(y0)) * M_PER_DEG
        dy = (dest[1] - y0) * M_PER_DEG
        steps = max(1, math.ceil(math.hypot(dx, dy) / (kmh / 3.6 * INTERVAL_S)))
        self.heading = (math.degrees(math.atan2(dx, dy)) + 360) % 360
        out = []
        for i in range(1, steps + 1):
            f = i / steps
            self.pos = (x0 + (dest[0] - x0) * f, y0 + (dest[1] - y0) * f)
            out.append(self._emit(max(20.0, kmh * self.rng.uniform(0.9, 1.1))))
        return out

    def near(self, ts: datetime) -> dict:
        return min(self.points, key=lambda p: abs(p["ts"] - ts))

    def drop(self, t0: datetime, t1: datetime) -> None:
        """Remove points in [t0, t1]: a tachograph gap."""
        self.points = [p for p in self.points if not t0 <= p["ts"] <= t1]


def _near(loc: tuple[float, float], dlon: float = OFFSET) -> tuple[float, float]:
    return loc[0] + dlon, loc[1]


def _build(seed: int):
    rng = random.Random(seed)
    tracks: list[Track] = []
    passages: list[tuple[str, dict, str]] = []  # (vehicle_id, tacho point, gantry_id)

    def track(vid: str, t0: datetime, pos: tuple[float, float]) -> Track:
        t = Track(vid, rng, t0, pos)
        tracks.append(t)
        return t

    # (a) illegal cut -> V-A1 -> D-001 -> V-A2 / V-A3
    t = track("V-A1", datetime(2025, 6, 5, 5, 30), DEP_A)
    t.drive(ZA, 50)
    t.stop(180)
    leg = t.drive(_near(D1, -OFFSET), 50)
    passages.append(("V-A1", leg[len(leg) // 2], "G-01"))
    t.stop(240)
    t.drive(DEP_A, 50)
    t.stop(120)
    t = track("V-A2", datetime(2025, 6, 5, 18, 50), (24.050, 47.700))
    t.drive(_near(D1), 40)
    t.stop(600)  # leaves ~20 h after V-A1 arrived
    leg = t.drive(CUSTOMS, 60)
    passages.append(("V-A2", leg[len(leg) // 2], "G-05"))  # matched: toll_consistency 1.0
    t.stop(60)  # customs at C-01: border stop (P4.1)
    t.drive(UKRAINE, 30)  # crosses the border line: border event (P4.2)
    t.stop(30)
    t = track("V-A3", datetime(2025, 6, 7, 2, 40), (24.050, 47.700))
    t.drive(_near(D1, 0.0), 40)
    t.stop(180)  # leaves ~45 h after V-A1 arrived
    t.drive((24.250, 47.780), 70)
    t.stop(30)
    t = track("V-A4", datetime(2025, 6, 9, 4, 40), (24.050, 47.700))
    t.drive(_near(D1), 40)
    t.stop(180)  # leaves ~4 days after: outside the 72 h window
    t.drive((24.250, 47.780), 70)
    t.stop(30)
    t = track("V-A5", datetime(2025, 6, 5, 2, 40), (24.050, 47.700))
    t.drive(_near(D1), 40)
    t.stop(180)  # already gone when V-A1 arrives
    t.drive((24.250, 47.780), 70)
    t.stop(30)

    # (b) partial cut -> V-B1 -> D-002 (unregistered)
    t = track("V-B1", datetime(2025, 6, 8, 6, 0), DEP_B)
    t.drive(ZB, 50)
    t.stop(120)
    t.drive(_near(D2), 50)
    t.stop(180)
    t.drive(DEP_B, 50)
    t.stop(60)
    t = track("V-B2", datetime(2025, 6, 7, 20, 0), (24.500, 47.520))
    t.drive(_near(D2), 40)
    t.stop(180)  # leaves before V-B1 arrives
    t.drive(DEP_B, 50)
    t.stop(30)

    # (c) illegal cut, tachograph gap + unmatched toll passage
    t = track("V-C1", datetime(2025, 6, 9, 4, 30), DEP_C)
    t.drive(ZC, 50)
    t.stop(120)
    left = t.t
    t.drive((24.400, 47.450), 50)  # ~55 min
    t.drive(_near(D3), 50)  # ~43 min
    t.stop(120)
    passages.append(("V-C1", t.near(left + timedelta(minutes=30)), "G-02"))  # inside the gap
    passages.append(("V-C1", t.near(left + timedelta(minutes=80)), "G-03"))  # matched
    t.drop(left + timedelta(minutes=13), left + timedelta(minutes=48))
    t = track("V-C2", datetime(2025, 6, 30, 8, 0), (23.700, 47.560))
    t.drive(ZC, 50)  # after t_after + HAUL_GRACE: out of the search period
    t.stop(120)
    t.drive((23.700, 47.560), 50)
    t.stop(30)

    # legal zone: a legal haul stops there
    t = track("V-D1", datetime(2025, 6, 6, 8, 0), (24.050, 47.780))
    t.drive(ZD, 40)
    t.stop(90)
    t.drive((24.100, 47.900), 50)
    t.stop(30)

    # illegal but quiet zone: decoys
    t = track("V-E1", datetime(2025, 6, 7, 9, 30), (24.900, 47.850))
    t.drive((24.860, 47.900), 40)  # ~4.5 km east of the zone
    t.stop(120)
    t.drive((24.900, 47.850), 40)
    t.stop(30)
    t = track("V-E2", datetime(2025, 6, 7, 11, 30), (24.790, 47.900))
    t.drive(ZE, 30)
    t.stop(10)  # too short for a stop
    t.drive((24.900, 47.950), 50)
    t.stop(30)

    # background traffic far from every zone
    t = track("V-G1", datetime(2025, 6, 4, 8, 0), (23.600, 47.430))
    leg = t.drive((25.000, 47.430), 70)
    passages.append(("V-G1", leg[len(leg) // 2], "G-04"))
    t.stop(45)
    t = track("V-G2", datetime(2025, 6, 6, 14, 0), (25.000, 47.430))
    t.drive((23.600, 47.430), 70)
    t.stop(45)
    return tracks, passages


# --- scenario definitions --------------------------------------------------------------
def _zones(rng: random.Random) -> list[LossArea]:
    zones = []
    for lid, (lon, lat) in CENTERS.items():
        w, h = SIZE[lid]
        geom = box(lon - w / 2, lat - h / 2, lon + w / 2, lat + h / 2)
        zones.append(
            LossArea(
                lid,
                geom,
                round(project_geom(geom).area / 10_000, 3),
                T_BEFORE,
                T_AFTER,
                "ndvi",
                round(rng.uniform(-0.55, -0.3), 3),
                round(rng.uniform(0.7, 0.95), 3),
            )
        )
    return zones


PERMITS = [  # permit_id, emitted_at, lon, lat
    ("P-A1", datetime(2025, 5, 28), ZA[0] + 0.005, ZA[1]),  # ~260 m from the cut: no cover
    ("P-A2", datetime(2025, 6, 18), ZA[0], ZA[1]),  # emitted after t_after: ignored
    ("P-B1", datetime(2025, 5, 20), ZB[0] - SIZE["LA-002"][0] / 2, ZB[1]),  # west edge: partial
    ("P-C1", datetime(2025, 3, 1), ZC[0], ZC[1]),  # older than the 30-day look-back: ignored
    ("P-D1", datetime(2025, 5, 25), ZD[0], ZD[1]),  # covers LA-004 completely
    ("P-X1", datetime(2025, 6, 2), 24.900, 47.450),  # unrelated
]
DEPOSITS = [  # deposit_id, name, lon, lat, registered
    ("D-001", "Depozit Baia", D1[0], D1[1], True),
    ("D-002", "Depozit clandestin", D2[0], D2[1], False),
    ("D-003", "Depozit Sat", D3[0], D3[1], True),
    ("D-004", "Depozit izolat", D4[0], D4[1], True),
]
GANTRIES = {"G-01": "DN18", "G-02": "DN17C", "G-03": "DN17C", "G-04": "DN18", "G-05": "DN18"}

EXPECTED = {
    "window": {"t_before": T_BEFORE.isoformat(), "t_after": T_AFTER.isoformat()},
    "zones": {
        "LA-001": {
            "scenario": "D-S3(a)",
            "classification": "illegal",
            "coverage_range": [0.0, 0.0],
            "permit_ids": [],
            "candidates": {
                "V-A1": {
                    "tamper_flag": False,
                    "toll_consistency": 1.0,
                    "n_gaps": 0,
                    "stop_kinds": ["other", "deposit", "other"],
                    "deposit_stops": [{"deposit_id": "D-001", "registered": True}],
                    "handoffs": ["V-A2", "V-A3"],  # best score first
                }
            },
            "not_candidates": ["V-A2", "V-A3", "V-A4", "V-A5", "V-D1"],
            "not_handoffs": ["V-A1", "V-A4", "V-A5"],
            "hops": {  # hand-off vehicles' onward routes (ARCHITECTURE 4, stage 4 step 3)
                "V-A2": {
                    "hop": 1,
                    "from_deposit_id": "D-001",
                    "tamper_flag": False,
                    "toll_consistency": 1.0,
                    "stop_kinds": ["deposit", "border", "other"],
                    "border_crossing_ids": ["C-01"],
                },
                "V-A3": {
                    "hop": 1,
                    "from_deposit_id": "D-001",
                    "tamper_flag": False,
                    "toll_consistency": None,
                    "stop_kinds": ["deposit", "other"],
                    "border_crossing_ids": [],
                },
            },
            "border_events": [{"vehicle_id": "V-A2", "crossing_id": "C-01", "direction": "exit"}],
            "case": {
                "journey_nodes": ["zone:LA-001", "deposit:D-001", "border:C-01"],
                "journey_vehicles": ["V-A1", "V-A2"],
                "factors": ["area_ha", "classification", "journey_confidence", "border_crossed"],
            },
        },
        "LA-002": {
            "scenario": "D-S3(b)",
            "classification": "partial",
            "coverage_range": [0.15, 0.45],
            "permit_ids": ["P-B1"],
            "candidates": {
                "V-B1": {
                    "tamper_flag": False,
                    "toll_consistency": None,
                    "n_gaps": 0,
                    "stop_kinds": ["other", "deposit", "other"],
                    "deposit_stops": [{"deposit_id": "D-002", "registered": False}],
                    "handoffs": [],
                }
            },
            "not_candidates": ["V-B2"],
            "not_handoffs": ["V-B2"],
            "hops": {},
            "border_events": [],
            "case": {
                "journey_nodes": ["zone:LA-002", "deposit:D-002"],
                "journey_vehicles": ["V-B1"],
                "factors": [
                    "area_ha",
                    "classification",
                    "journey_confidence",
                    "unregistered_deposit",
                ],
            },
        },
        "LA-003": {
            "scenario": "D-S3(c)",
            "classification": "illegal",
            "coverage_range": [0.0, 0.0],
            "permit_ids": [],
            "candidates": {
                "V-C1": {
                    "tamper_flag": True,
                    "toll_consistency": 0.5,
                    "n_gaps": 1,
                    "stop_kinds": ["other", "deposit"],
                    "deposit_stops": [{"deposit_id": "D-003", "registered": True}],
                    "handoffs": [],
                }
            },
            "not_candidates": ["V-C2"],
            "not_handoffs": [],
            "hops": {},
            "border_events": [],
            "case": {
                "journey_nodes": ["zone:LA-003", "deposit:D-003"],
                "journey_vehicles": ["V-C1"],
                "factors": ["area_ha", "classification", "journey_confidence", "tamper_flag"],
            },
        },
        "LA-004": {
            "scenario": "legal",
            "classification": "legal",
            "coverage_range": [0.99, 1.0],
            "permit_ids": ["P-D1"],
            "candidates": {},
            "not_candidates": ["V-D1"],
            "not_handoffs": [],
            "hops": {},
            "border_events": [],
            "case": None,  # legal: no case (SPECS 6.2)
        },
        "LA-005": {
            "scenario": "quiet",
            "classification": "illegal",
            "coverage_range": [0.0, 0.0],
            "permit_ids": [],
            "candidates": {},
            "not_candidates": ["V-E1", "V-E2"],
            "not_handoffs": [],
            "hops": {},
            "border_events": [],
            "case": {
                "journey_nodes": None,
                "journey_vehicles": [],
                "factors": ["area_ha", "classification"],
            },  # fmt: skip
        },
    },
}


# --- writers ---------------------------------------------------------------------------
_TS = pa.timestamp("us")
_TACHO = pa.schema(
    [
        ("vehicle_id", pa.string()),
        ("ts", _TS),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("speed_kmh", pa.float64()),
        ("heading", pa.float64()),
        ("driver_card_id", pa.string()),
        ("activity", pa.string()),
    ]
)  # D3
_TOLL = pa.schema(
    [
        ("vehicle_id", pa.string()),
        ("plate", pa.string()),
        ("gantry_id", pa.string()),
        ("gantry_lon", pa.float64()),
        ("gantry_lat", pa.float64()),
        ("ts", _TS),
        ("road", pa.string()),
        ("direction", pa.string()),
    ]
)  # D4
_PERMIT = pa.schema(
    [
        ("permit_id", pa.string()),
        ("emitted_at", _TS),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("volume_m3", pa.float64()),
        ("species", pa.string()),
        ("holder", pa.string()),
        ("vehicle_id", pa.string()),
    ]
)  # D5
_DEPOSIT = pa.schema(
    [
        ("deposit_id", pa.string()),
        ("name", pa.string()),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
        ("footprint", pa.string()),
        ("registered", pa.bool_()),
        ("source", pa.string()),
        ("confidence", pa.float64()),
    ]
)  # D6
_VEHICLE = pa.schema(
    [
        ("vehicle_id", pa.string()),
        ("plate", pa.string()),
        ("class", pa.string()),
        ("capacity_m3", pa.float64()),
        ("country", pa.string()),
    ]
)  # D8


def _write_partitioned(rows: list[dict], schema: pa.Schema, root: Path, order: str) -> None:
    """Parquet partitioned by ``day=YYYY-MM-DD`` (the day column lives in the path only)."""
    con = duckdb.connect()
    con.register("t", pa.Table.from_pylist(rows, schema=schema))
    root.mkdir(parents=True, exist_ok=True)
    con.execute(
        f"COPY (SELECT *, strftime(ts, '%Y-%m-%d') AS day FROM t ORDER BY {order}) "
        f"TO '{root.as_posix()}' (FORMAT parquet, PARTITION_BY (day), OVERWRITE_OR_IGNORE)"
    )
    con.close()


_CROSSING = pa.schema(
    [
        ("crossing_id", pa.string()),
        ("name", pa.string()),
        ("lon", pa.float64()),
        ("lat", pa.float64()),
    ]
)  # D7


def _write_borders(path: Path) -> None:
    """D7 boundary as GeoParquet: border_id, name, geom (POLYGON, EPSG:4326)."""
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    con.execute(
        f"COPY (SELECT 'RO' AS border_id, 'Romania' AS name, ST_GeomFromText(?) AS geom) "
        f"TO '{path.as_posix()}' (FORMAT parquet)",
        [ROMANIA.wkt],
    )
    con.close()


def _write_table(rows: list[dict], schema: pa.Schema, path: Path) -> None:
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path)


def _write_points(rows: list[dict], schema: pa.Schema, path: Path) -> None:
    """GeoParquet with a ``geom`` POINT (and ``footprint`` WKT -> GEOMETRY), like convert.py."""
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    con.register("t", pa.Table.from_pylist(rows, schema=schema))
    replace = (
        " REPLACE (ST_GeomFromText(footprint) AS footprint)" if "footprint" in schema.names else ""
    )
    con.execute(
        f"COPY (SELECT *{replace}, ST_Point(lon, lat) AS geom FROM t) "
        f"TO '{path.as_posix()}' (FORMAT parquet)"
    )
    con.close()


def simulate(data_dir: Path | str, run_dir: Path | str, seed: int = 42) -> dict:
    """Write all simulated inputs; return the expected answers (``EXPECTED``)."""
    data_dir, run_dir = Path(data_dir), Path(run_dir)
    cur = data_dir / "curated"
    cur.mkdir(parents=True, exist_ok=True)
    run_dir.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)

    write_loss_areas(_zones(rng), run_dir / "s1_loss_areas.parquet")  # P1.6

    tracks, passages = _build(seed)
    tacho = [p for t in tracks for p in t.points]
    _write_partitioned(tacho, _TACHO, cur / "tachograph", "vehicle_id, ts")

    plates = {vid: f"MM-{i + 1:02d}-FGD" for i, vid in enumerate(sorted(VEHICLES))}
    toll = []
    for vid, p, gantry in passages:
        toll.append(
            {
                "vehicle_id": vid,
                "plate": plates[vid],
                "gantry_id": gantry,
                "gantry_lon": p["lon"],
                "gantry_lat": round(p["lat"] + 0.0003, 6),  # ~33 m off
                "ts": p["ts"],
                "road": GANTRIES[gantry],
                "direction": "N",
            }
        )
    _write_partitioned(toll, _TOLL, cur / "toll", "ts, vehicle_id")

    _write_points(
        [
            {
                "permit_id": pid,
                "emitted_at": ts,
                "lon": lon,
                "lat": lat,
                "volume_m3": round(rng.uniform(50, 400), 1),
                "species": rng.choice(["fir", "beech"]),
                "holder": f"H-{i:04d}",
                "vehicle_id": None,
            }
            for i, (pid, ts, lon, lat) in enumerate(PERMITS)
        ],
        _PERMIT,
        cur / "sumal_permits.parquet",
    )
    _write_points(
        [
            {
                "deposit_id": d,
                "name": n,
                "lon": lon,
                "lat": lat,
                "footprint": None,
                "registered": reg,
                "source": "flypix",
                "confidence": 0.9,
            }
            for d, n, lon, lat, reg in DEPOSITS
        ],
        _DEPOSIT,
        cur / "deposits.parquet",
    )
    _write_borders(cur / "borders.parquet")
    _write_points(
        [{"crossing_id": c, "name": n, "lon": lon, "lat": lat} for c, n, lon, lat in CROSSINGS],
        _CROSSING,
        cur / "border_crossings.parquet",
    )
    _write_table(
        [
            {"vehicle_id": vid, "plate": plates[vid], "class": c, "capacity_m3": cap, "country": ct}
            for vid, (c, cap, ct) in sorted(VEHICLES.items())
        ],
        _VEHICLE,
        cur / "vehicles.parquet",
    )

    (data_dir / "expected.json").write_text(json.dumps(EXPECTED, indent=2, sort_keys=True))
    return EXPECTED


if __name__ == "__main__":
    import sys

    out = simulate(sys.argv[1], sys.argv[2])
    print(f"simulated {len(out['zones'])} zones into {sys.argv[1]}")

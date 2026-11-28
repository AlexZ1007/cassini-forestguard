#!/usr/bin/env python
"""Deterministic synthetic pipeline inputs for the 310 Sentinel-2 loss zones (May vs July 2026).

Writes into ``datasets/synthetic/`` (repo root) five CSVs in the ingest schema
(``forestguard.ingest.convert.KINDS``):

    sumal_apv_sintetic.csv          kind sumal       APV permit points (legal / partial cover)
    deposits.csv                    kind deposits    real registered deposits + unregistered ones
    vehicles.csv                    kind vehicles
    tachograph_sintetic_2026.csv    kind tachograph  planted truck journeys + northern background
    toll_ro_sintetic_2026.csv       kind toll        gantry passages on real national roads

plus ``border_crossings.csv`` (road crossings, from data/CSV/puncte_frontiera_cu_vecini.csv).

Design (see zone_lookup.classify_zone): a zone is LEGAL when >= 50 % of it lies within 100 m of
a permit point emitted 2026-05-01..07-31, PARTIAL when 0 < coverage < 50 %, ILLEGAL at 0.
About a dozen *isolated* zones are kept illegal (one per region of the country), three partial,
everything else legal (permit grid inside the polygon, verified with the pipeline's own maths).
Truck journeys are planted at most illegal zones (stop at the zone, haul to a deposit, toll
passages on the way) incl. a hand-off to a border crossing, a tachograph gap that hides a toll
gantry (tamper), a haul to an unregistered deposit, and background trucks.

Re-runnable and seeded: ``python scripts/generate_synthetic_inputs.py [--seed 7]``.
Optional ``--curated-dir DIR`` also writes borders.parquet / border_crossings.parquet (D7, which
has no CSV ingest) using a crude Romania outline, so border events can be detected.
"""

from __future__ import annotations

import argparse
import csv
import math
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from forestguard.pipeline.simulated import Track
from forestguard.pipeline.zone_lookup import project_geom, read_loss_areas, to_laea

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
LOSS_PARQUET = (
    BACKEND / "data/snapshots/loss_cache/loss_2026_05_MAI_vs_2026_07_IULIE_71eff2463d.parquet"
)
APV_CSV = ROOT / "AvizeInspectorulPadurii/apv.csv"
DEPOZITE_CSV = ROOT / "AvizeInspectorulPadurii/depozite.csv"
TACHO_NORTH = ROOT / "datasets/tachograph_northern_romania_5000.csv"
BORDER_CSV = ROOT / "data/CSV/puncte_frontiera_cu_vecini.csv"

PERMIT_R = 100.0
M_DEG = 111_320.0

# ----------------------------------------------------------------------------- reference data
# county code, seat lon, lat (used to name APV numbers by the nearest county)
COUNTIES = [
    ("AB", 23.57, 46.07), ("AR", 21.31, 46.18), ("AG", 24.87, 44.86), ("BC", 26.91, 46.57),
    ("BH", 21.92, 47.05), ("BN", 24.50, 47.13), ("BT", 26.67, 47.75), ("BV", 25.60, 45.65),
    ("BR", 27.97, 45.27), ("BZ", 26.82, 45.15), ("CS", 21.89, 45.30), ("CJ", 23.60, 46.77),
    ("CT", 28.65, 44.18), ("CV", 25.79, 45.87), ("DB", 25.46, 44.93), ("DJ", 23.80, 44.32),
    ("GL", 28.05, 45.43), ("GR", 25.97, 43.90), ("GJ", 23.28, 45.04), ("HR", 25.80, 46.36),
    ("HD", 22.90, 45.88), ("IL", 27.37, 44.56), ("IS", 27.59, 47.16), ("IF", 26.05, 44.55),
    ("MM", 23.58, 47.66), ("MH", 22.66, 44.63), ("MS", 24.56, 46.54), ("NT", 26.37, 46.93),
    ("OT", 24.37, 44.43), ("PH", 26.02, 44.94), ("SM", 22.88, 47.79), ("SJ", 23.06, 47.19),
    ("SB", 24.15, 45.80), ("SV", 26.25, 47.65), ("TR", 25.33, 43.97), ("TM", 21.23, 45.75),
    ("TL", 28.80, 45.18), ("VS", 27.73, 46.64), ("VL", 24.37, 45.10), ("VN", 27.18, 45.70),
    ("B", 26.10, 44.43),
]  # fmt: skip

# toll / rovinieta-style gantries: id, road, lon, lat (approximate real positions on the road)
GANTRIES = [
    ("RO-A1-012", "A1", 25.75, 44.62), ("RO-A1-031", "A1", 25.28, 44.78),
    ("RO-A1-052", "A1", 24.93, 44.87), ("RO-A1-120", "A1", 23.78, 45.88),
    ("RO-A1-148", "A1", 23.30, 45.90), ("RO-A1-176", "A1", 22.72, 45.87),
    ("RO-A1-204", "A1", 22.10, 45.78), ("RO-A1-232", "A1", 21.60, 45.75),
    ("RO-A2-021", "A2", 26.35, 44.50), ("RO-A2-052", "A2", 26.72, 44.55),
    ("RO-A2-081", "A2", 27.10, 44.55), ("RO-A2-109", "A2", 27.60, 44.52),
    ("RO-A2-142", "A2", 28.02, 44.35), ("RO-A2-170", "A2", 28.30, 44.26),
    ("RO-A3-014", "A3", 26.05, 44.75), ("RO-A3-210", "A3", 23.30, 46.75),
    ("RO-A3-236", "A3", 22.95, 47.00), ("RO-A3-262", "A3", 22.40, 47.05),
    ("RO-A10-014", "A10", 23.78, 46.10), ("RO-A10-032", "A10", 23.72, 46.35),
    ("RO-DN1-041", "DN1", 25.95, 45.05), ("RO-DN1-062", "DN1", 25.90, 45.30),
    ("RO-DN1-088", "DN1", 25.62, 45.58), ("RO-DN1-130", "DN1", 24.97, 45.84),
    ("RO-DN1-221", "DN1", 23.40, 46.78), ("RO-DN1-256", "DN1", 22.70, 46.98),
    ("RO-DN2-070", "DN2", 26.82, 45.14), ("RO-DN2-110", "DN2", 27.18, 45.70),
    ("RO-DN2-148", "DN2", 27.05, 46.05), ("RO-DN2-186", "DN2", 26.95, 46.40),
    ("RO-DN2-215", "DN2", 26.92, 46.92), ("RO-DN2-256", "DN2", 26.55, 47.30),
    ("RO-DN2-290", "DN2", 26.25, 47.62), ("RO-DN2B-018", "DN2B", 27.75, 45.40),
    ("RO-DN6-045", "DN6", 25.20, 44.40), ("RO-DN6-102", "DN6", 24.50, 44.32),
    ("RO-DN6-160", "DN6", 23.80, 44.31), ("RO-DN6-198", "DN6", 23.30, 44.30),
    ("RO-DN6-240", "DN6", 22.90, 44.52), ("RO-DN6-262", "DN6", 22.67, 44.62),
    ("RO-DN7-040", "DN7", 24.55, 45.10), ("RO-DN7-070", "DN7", 24.30, 45.30),
    ("RO-DN7-104", "DN7", 24.28, 45.62), ("RO-DN15-020", "DN15", 24.55, 46.58),
    ("RO-DN15-066", "DN15", 24.72, 46.78), ("RO-DN15-120", "DN15", 25.90, 46.85),
    ("RO-DN17-030", "DN17", 24.90, 47.30), ("RO-DN17-072", "DN17", 25.37, 47.35),
    ("RO-DN17-110", "DN17", 25.90, 47.50), ("RO-DN19-020", "DN19", 22.45, 47.62),
    ("RO-DN19-052", "DN19", 22.02, 47.40), ("RO-DN1C-031", "DN1C", 23.40, 47.30),
    ("RO-DN18-008", "DN18", 23.80, 47.68), ("RO-DN22-040", "DN22", 28.55, 45.17),
    ("RO-DN22-070", "DN22", 28.25, 45.19), ("RO-DN22C-010", "DN22C", 28.05, 45.35),
    ("RO-DN39-012", "DN39", 28.55, 44.28), ("RO-DN3-044", "DN3", 27.40, 44.35),
    ("RO-DN7-190", "DN7", 22.40, 45.88),
    ("RO-DN24-010", "DN24", 27.62, 47.00), ("RO-DN24-045", "DN24", 27.73, 46.64),
    ("RO-DN24-082", "DN24", 27.65, 46.25), ("RO-DN24-118", "DN24", 27.43, 45.88),
    ("RO-DN2A-031", "DN2A", 27.75, 44.58), ("RO-DN2A-070", "DN2A", 28.35, 44.35),
    ("RO-DN22-005", "DN22", 28.45, 45.27), ("RO-DN67-020", "DN67", 23.05, 44.82),
    ("RO-DN56-021", "DN56", 23.20, 44.15), ("RO-DN56-048", "DN56", 22.93, 44.10),
    ("RO-DN65-030", "DN65", 24.60, 44.60), ("RO-DN73-025", "DN73", 25.20, 45.30),
    ("RO-DN3-090", "DN3", 26.80, 44.40), ("RO-DN2-040", "DN2", 26.60, 44.95),
    ("RO-DN11-020", "DN11", 26.10, 45.75), ("RO-DN12-012", "DN12", 25.80, 46.35),
    ("RO-DN13-031", "DN13", 24.90, 46.55), ("RO-DN16-009", "DN16", 24.65, 47.05),
    ("RO-DN59-020", "DN59", 21.45, 45.55),
    ("RO-DN68-014", "DN68", 21.85, 45.65), ("RO-DN7-165", "DN7", 22.95, 45.90),
]  # fmt: skip

NAME_A = ["Silva", "Carpatina", "Padurea", "Lemn", "Foresta", "Brad", "Fag", "Stejar", "Codru",
          "Munte", "Valea", "Ardeal", "Transilvana", "Bucovina", "Dacia", "Nordic"]  # fmt: skip
NAME_B = ["Wood", "Trans", "Forest", "Cherestea", "Exploatare", "Prod", "Impex", "Group",
          "Logistic", "Com", "Invest", "Service"]  # fmt: skip
SPECIES = ["FAG", "MOLID", "BRAD", "STEJAR", "CARPEN", "DIVERSE MOI", "DIVERSE TARI"]
LETTERS = ["ABC", "BDF", "CLR", "DMT", "FGH", "GRN", "KLM", "LTP", "MRS", "PNV", "RTV", "STU"]

# regions: name, (lon0, lon1, lat0, lat1), target ha, status
REGIONS = [
    ("NW Satu Mare-Oas", (21.8, 24.6, 47.2, 48.1), 7, "illegal"),
    ("Apuseni", (22.5, 23.6, 46.0, 47.1), 6, "illegal"),
    ("Banat", (20.4, 21.4, 45.0, 46.5), 5, "illegal"),
    ("Oltenia", (22.6, 24.5, 43.9, 45.0), 7, "illegal"),
    ("Muntenia", (24.5, 27.0, 44.3, 45.5), 13, "illegal"),
    ("Moldova Nord", (25.5, 27.9, 46.4, 48.0), 5, "illegal"),
    ("Moldova Sud", (26.5, 28.1, 45.4, 46.4), 13, "illegal"),
    ("Dobrogea", (27.8, 28.7, 43.8, 44.9), 19, "illegal"),
    ("Delta Dunarii", (28.9, 29.4, 45.0, 45.5), 148, "illegal"),
    ("Curbura Carpatilor", (25.8, 26.6, 45.5, 46.1), 6, "illegal"),
    ("Transilvania centru", (24.0, 25.5, 46.0, 47.0), 5, "illegal"),
    ("Crisana-Banat (partial)", (21.4, 22.3, 45.0, 46.5), 5, "partial"),
    ("Baragan (partial)", (26.5, 27.9, 44.3, 45.2), 5, "partial"),
    ("Sud Dobrogea (partial)", (27.5, 28.6, 43.9, 44.7), 5, "partial"),
]

# truck scenarios per region
CASES = {
    "NW Satu Mare-Oas": dict(dep="real"),
    "Apuseni": dict(dep="real"),
    "Banat": dict(dep="unreg"),
    "Oltenia": dict(dep="real", gap=True),
    "Moldova Nord": dict(dep="real"),
    "Moldova Sud": dict(dep="real", handoff="Albita Rutier"),
    "Delta Dunarii": dict(dep="real", extra_truck=True),
    "Baragan (partial)": dict(dep="real"),
    "Sud Dobrogea (partial)": dict(dep="real"),
}


# ----------------------------------------------------------------------------- geometry helpers
def deg_per_m(lat: float) -> tuple[float, float]:
    return 1 / (M_DEG * math.cos(math.radians(lat))), 1 / M_DEG


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat = math.radians((a[1] + b[1]) / 2)
    return math.hypot((a[0] - b[0]) * math.cos(lat), a[1] - b[1]) * M_DEG / 1000


def inv_laea(x: float, y: float, lon0: float, lat0: float) -> tuple[float, float]:
    """Inverse of to_laea by Newton iteration (a few metres accurate is plenty here)."""
    lon, lat = lon0, lat0
    for _ in range(4):
        px, py = to_laea(lon, lat)
        d = 1e-4
        ax, ay = to_laea(lon + d, lat)
        bx, by = to_laea(lon, lat + d)
        j = np.array([[(ax - px) / d, (bx - px) / d], [(ay - py) / d, (by - py) / d]])
        dlon, dlat = np.linalg.solve(j, [x - px, y - py])
        lon, lat = lon + dlon, lat + dlat
    return lon, lat


def county_of(lon: float, lat: float) -> str:
    return min(COUNTIES, key=lambda c: km((lon, lat), (c[1], c[2])))[0]


class Z:
    """One loss zone with metric geometry."""

    def __init__(self, la):
        self.id = la.loss_id
        self.geom = la.geom
        self.ha = la.area_ha
        self.m = project_geom(la.geom)
        c = la.geom.centroid
        self.lon, self.lat = c.x, c.y
        rp = la.geom.representative_point()
        self.rep = (rp.x, rp.y)
        self.county = county_of(self.lon, self.lat)
        self.iso_m = 1e9  # distance to nearest other zone (metres)
        self.status = "legal"
        self.region = ""


def circles_cover(zone: Z, pts_lonlat: list[tuple[float, float]]) -> float:
    if not pts_lonlat:
        return 0.0
    circ = unary_union([Point(*to_laea(x, y)).buffer(PERMIT_R) for x, y in pts_lonlat])
    return zone.m.intersection(circ).area / zone.m.area


def legal_points(zone: Z) -> list[tuple[float, float]]:
    """Grid (~120 m) of permit points inside the polygon, topped up until coverage >= 0.85."""
    minx, miny, maxx, maxy = zone.m.bounds
    pts_m = [to_laea(*zone.rep)]
    x = minx + 60
    while x < maxx:
        y = miny + 60
        while y < maxy:
            if zone.m.buffer(-8).contains(Point(x, y)):
                pts_m.append((x, y))
            y += 120
        x += 120
    pts = [inv_laea(x, y, zone.lon, zone.lat) for x, y in pts_m]
    for _ in range(40):
        if circles_cover(zone, pts) >= 0.85:
            break
        circ = unary_union([Point(*to_laea(x, y)).buffer(PERMIT_R) for x, y in pts])
        rest = zone.m.difference(circ)
        if rest.is_empty:
            break
        p = rest.representative_point()
        pts.append(inv_laea(p.x, p.y, zone.lon, zone.lat))
    return pts


def partial_points(zone: Z, rng: random.Random) -> list[tuple[float, float]]:
    """1-3 points that cover ~15-33 % of the zone."""
    minx, miny, maxx, maxy = zone.m.bounds
    cands = [(x, y) for x, y in zone.m.exterior.coords]
    for _ in range(300):
        cands.append((rng.uniform(minx, maxx), rng.uniform(miny, maxy)))
    chosen: list[tuple[float, float]] = []
    cov = 0.0
    for _ in range(3):
        best, best_cov = None, cov
        for c in cands:
            circ = unary_union([Point(*q).buffer(PERMIT_R) for q in chosen + [c]])
            cv = zone.m.intersection(circ).area / zone.m.area
            if cv <= 0.33 and abs(cv - 0.24) < abs(best_cov - 0.24) and cv > cov:
                best, best_cov = c, cv
        if best is None:
            break
        chosen.append(best)
        cov = best_cov
        if cov >= 0.15:
            break
    return [inv_laea(x, y, zone.lon, zone.lat) for x, y in chosen]


# ----------------------------------------------------------------------------- route planning
def bearing_pt(p: tuple[float, float], bearing_deg: float, dist_km: float) -> tuple[float, float]:
    dlon, dlat = deg_per_m(p[1])
    b = math.radians(bearing_deg)
    return p[0] + math.sin(b) * dist_km * 1000 * dlon, p[1] + math.cos(b) * dist_km * 1000 * dlat


def plan_route(a, b, rng, force_gantry=False, max_off_km=30.0):
    """Waypoints a -> b: [(lon, lat, gantry-tuple-or-None)] including a curve + road gantries."""
    lat0 = (a[1] + b[1]) / 2
    kx = math.cos(math.radians(lat0))
    ax, ay, bx, by = a[0] * kx, a[1], b[0] * kx, b[1]
    L2 = (bx - ax) ** 2 + (by - ay) ** 2 or 1e-9
    found = []
    for g in GANTRIES:
        gx, gy = g[2] * kx, g[3]
        t = ((gx - ax) * (bx - ax) + (gy - ay) * (by - ay)) / L2
        off = math.hypot(gx - (ax + t * (bx - ax)), gy - (ay + t * (by - ay))) * 111.32
        found.append((t, off, g))
    good = sorted(
        (f for f in found if 0.10 < f[0] < 0.90 and f[1] <= max_off_km), key=lambda f: f[0]
    )
    if not good and force_gantry:
        mid = min((f for f in found if 0.1 < f[0] < 0.9), key=lambda f: f[1], default=None)
        good = [mid] if mid else []
    chosen = []
    for f in good:
        if not chosen or (f[0] - chosen[-1][0]) * math.sqrt(L2) * 111.32 > 12:
            chosen.append(f)
    chosen = chosen[:3]
    wps = [(a[0], a[1], None)]
    pts = [(f[2][2], f[2][3], f[2]) for f in chosen] + [(b[0], b[1], None)]
    for p in pts:
        prev = wps[-1]
        d = km((prev[0], prev[1]), (p[0], p[1]))
        if d > 15:  # one lateral waypoint so legs are not ruler-straight
            side = rng.choice([-1, 1]) * rng.uniform(0.03, 0.06) * d
            mx, my = (prev[0] + p[0]) / 2, (prev[1] + p[1]) / 2
            brg = math.degrees(math.atan2((p[0] - prev[0]) * kx, p[1] - prev[1]))
            m = bearing_pt((mx, my), brg + 90, side)
            wps.append((m[0], m[1], None))
        wps.append(p)
    return wps[1:]


class Truck(Track):
    def __init__(self, vid, rng, t0, pos, card):
        super().__init__(vid, rng, t0, pos)
        self.card = card

    def _emit(self, speed):
        p = super()._emit(speed)
        p["driver_card_id"] = self.card
        return p

    def stop(self, minutes, activity="rest"):
        n = len(self.points)
        super().stop(minutes)
        for p in self.points[n:]:
            p["activity"] = activity
        return self


def line_of(t) -> LineString:
    return LineString([(p["lon"], p["lat"]) for p in t.points])


def heading_dir(h: float) -> str:
    return ["N", "E", "S", "W"][int(((h + 45) % 360) // 90)]


# ----------------------------------------------------------------------------- the generator
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--loss", type=Path, default=LOSS_PARQUET, help="stage-1 loss areas parquet")
    ap.add_argument("--out", type=Path, default=ROOT / "datasets/synthetic")
    ap.add_argument("--curated-dir", type=Path, default=None,
                    help="also write borders.parquet + border_crossings.parquet here (D7)")  # noqa: E501
    ap.add_argument("--real-apv", type=int, default=250, help="real 2026 APV rows to mix in")
    args = ap.parse_args()
    rng = random.Random(args.seed)
    args.out.mkdir(parents=True, exist_ok=True)

    zones = [Z(la) for la in read_loss_areas(args.loss)]
    zones.sort(key=lambda z: z.id)
    for z in zones:
        z.iso_m = min((z.m.distance(o.m) for o in zones if o is not z), default=1e9)

    # ---- choose illegal / partial zones: isolated, per region, size close to the target
    chosen: dict[str, Z] = {}
    for name, (x0, x1, y0, y1), tha, status in REGIONS:
        cand = [
            z for z in zones
            if x0 <= z.lon <= x1 and y0 <= z.lat <= y1 and z.status == "legal" and z.iso_m >= 400
            and all(km((z.lon, z.lat), (c.lon, c.lat)) > 6 for c in chosen.values())
        ]  # fmt: skip
        if not cand:
            print(f"!! no isolated candidate for {name}", file=sys.stderr)
            continue
        z = min(cand, key=lambda z: (abs(z.ha - tha), z.id))
        z.status, z.region = status, name
        chosen[name] = z

    # ---- deposits
    dep = pd.read_csv(DEPOZITE_CSV, encoding="utf-8-sig")
    dep_xy = dep[["lng", "lat"]].to_numpy()
    zone_m = [z.m for z in zones]

    def zone_dist_m(lon: float, lat: float) -> float:
        p = Point(*to_laea(lon, lat))
        return min(m.distance(p) for m in zone_m)

    def pick_real_deposit(z: Z, lo=25.0, hi=70.0):
        dkm = np.hypot(
            (dep_xy[:, 0] - z.lon) * math.cos(math.radians(z.lat)), dep_xy[:, 1] - z.lat
        ) * M_DEG / 1000  # fmt: skip
        ok = np.where((dkm >= lo) & (dkm <= hi))[0]
        if len(ok) == 0:
            ok = np.argsort(dkm)[:50]
        # busiest deposits first, but far from every loss zone (stop must not look like a cut)
        ok = sorted(
            ok, key=lambda i: (-float(dep.total_avize.iloc[i]), int(dep.id_depozit.iloc[i]))
        )
        for i in ok[:40]:
            if zone_dist_m(dep_xy[i][0], dep_xy[i][1]) > 3000:
                r = dep.iloc[i]
                return f"D-{int(r.id_depozit)}", (float(r.lng), float(r.lat)), True
        r = dep.iloc[ok[0]]
        return f"D-{int(r.id_depozit)}", (float(r.lng), float(r.lat)), True

    unreg: list[dict] = []

    def make_unreg_deposit(z: Z):
        for _ in range(50):
            p = bearing_pt(z.rep, rng.uniform(0, 360), rng.uniform(12, 22))
            near = np.hypot((dep_xy[:, 0] - p[0]) * 0.7, dep_xy[:, 1] - p[1]) * M_DEG
            if near.min() > 1500 and zone_dist_m(*p) > 3000:
                break
        n = len(unreg) + 1
        w, h = 35 * deg_per_m(p[1])[0], 22 * deg_per_m(p[1])[1]
        fp = Polygon(
            [(p[0] - w, p[1] - h), (p[0] + w, p[1] - h), (p[0] + w, p[1] + h), (p[0] - w, p[1] + h)]
        )
        did = f"D-FX{n:03d}"
        unreg.append(dict(
            deposit_id=did, name=f"Depozit nedeclarat FX-{n:03d} ({county_of(*p)})",
            lon=round(p[0], 6), lat=round(p[1], 6), footprint=fp.wkt, registered="false",
            source="flypix", confidence=round(rng.uniform(0.62, 0.9), 2),
        ))  # fmt: skip
        return did, p, False

    # ---- permits ---------------------------------------------------------------------------
    permits: list[dict] = []
    apv_no = [100]
    holders: dict[str, str] = {}

    def holder(key: str) -> str:
        if key not in holders:
            holders[key] = f"SC {rng.choice(NAME_A)} {rng.choice(NAME_B)} SRL"
        return holders[key]

    def add_apv(z: Z, pts: list[tuple[float, float]]):
        apv_no[0] += rng.randint(3, 40)
        base = datetime(2026, 5, 4) + timedelta(days=rng.randint(0, 70), hours=rng.randint(6, 15))
        mix = rng.choice(SPECIES) if rng.random() < 0.5 else " / ".join(rng.sample(SPECIES, 2))
        total = z.ha * rng.uniform(200, 350)
        w = [rng.uniform(0.7, 1.3) for _ in pts]
        for k, (p, wi) in enumerate(zip(pts, w, strict=True), 1):
            ts = base + timedelta(hours=rng.randint(0, 20))
            permits.append(dict(
                permit_id=f"APV-2026-{z.county}-{apv_no[0]:05d}/{k:02d}",
                emitted_at=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                lon=round(p[0], 6), lat=round(p[1], 6),
                volume_m3=round(total * wi / sum(w), 1), species=mix,
                holder=holder(f"{z.id}"), vehicle_id="",
            ))  # fmt: skip

    for z in zones:
        if z.status == "legal":
            add_apv(z, legal_points(z))
        elif z.status == "partial":
            add_apv(z, partial_points(z, rng))

    # optional real 2026 APV rows far from the planted illegal / partial zones
    risky = unary_union([z.m.buffer(600) for z in zones if z.status != "legal"])
    apv = pd.read_csv(APV_CSV, encoding="utf-8-sig", low_memory=False)
    apv = apv[(apv.an == 2026) & apv.lat.notna() & apv.lng.notna()].sort_values("numar")
    real_rows = apv.sample(min(len(apv), args.real_apv * 4), random_state=args.seed)
    n_real = 0
    for r in real_rows.itertuples():
        if n_real >= args.real_apv:
            break
        if risky.contains(Point(*to_laea(r.lng, r.lat))):
            continue
        ts = datetime(2026, 5, 2) + timedelta(minutes=rng.randint(0, 79 * 24 * 60))
        vol = float(r.volum_m3) if pd.notna(r.volum_m3) else round(rng.uniform(5, 300), 1)
        permits.append(dict(
            permit_id=f"APV-{int(r.numar)}", emitted_at=ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
            lon=round(float(r.lng), 6), lat=round(float(r.lat), 6), volume_m3=round(vol, 1),
            species=rng.choice(SPECIES),
            holder=(str(r.ocol) if pd.notna(r.ocol) else f"SC {rng.choice(NAME_A)} SRL"),
            vehicle_id="",
        ))  # fmt: skip
        n_real += 1
    permits.sort(key=lambda p: p["permit_id"])

    # ---- vehicles, tachograph, toll -----------------------------------------------------------
    vehicles: dict[str, dict] = {}
    tacho: list[dict] = []
    tolls: list[dict] = []
    plates: set[str] = set()

    def new_plate(county: str) -> str:
        for _ in range(100):
            p = f"{county}-{rng.randint(10, 99)}-{rng.choice(LETTERS)}"
            if p not in plates:
                plates.add(p)
                return p
        raise RuntimeError("plates")

    def new_vehicle(county: str, cls: str, country="RO") -> str:
        v = new_plate(county)
        cap = {"log_truck": rng.choice([24, 26, 28, 30]), "trailer": rng.choice([32, 34, 36]),
               "van": 3, "other": 10}[cls]  # fmt: skip
        vehicles[v] = dict(vehicle_id=v, plate=v, class_=cls, capacity_m3=cap, country=country)
        return v

    def card() -> str:
        return "RO" + "".join(str(rng.randint(0, 9)) for _ in range(14))

    def toll_row(t: Truck, g, p: dict) -> None:
        ts = p["ts"] + timedelta(seconds=rng.randint(-100, 150))
        tolls.append(dict(
            vehicle_id=t.vid, plate=t.vid, gantry_id=g[0], gantry_lon=g[2], gantry_lat=g[3],
            ts=ts, road=g[1], direction=heading_dir(p["heading"]),
        ))  # fmt: skip

    def haul(t: Truck, dest, rng_, kmh, force_gantry=False, gap=False):
        """Drive t from its position to dest via waypoints; toll passages at gantries."""
        gap_done = False
        for lon, lat, g in plan_route(t.pos, dest, rng_, force_gantry=gap or force_gantry):
            leg = t.drive((lon, lat), kmh)
            if g is not None and leg:
                p = leg[-1]
                toll_row(t, g, p)
                if gap and not gap_done and len(leg) > 5:
                    gap_done = True
                    t.drop(p["ts"] - timedelta(minutes=36), p["ts"] + timedelta(minutes=36))
        return gap_done

    cases_out = []
    domestic: list[LineString] = []  # routes that must stay inside the (crude) outline
    deposit_list: list[dict] = []

    def run_case(z: Z, spec: dict, t_start: datetime):
        dep_id, dep_pos, registered = (
            make_unreg_deposit(z) if spec["dep"] == "unreg" else pick_real_deposit(z)
        )
        dpos = (dep_pos[0] + 0.0004, dep_pos[1] + 0.0002)  # park ~35 m from the point
        vid = new_vehicle(z.county, "log_truck")
        t = Truck(vid, rng, t_start, bearing_pt(z.rep, rng.uniform(0, 360), 14), card())
        t.drive(z.rep, 48)
        t.stop(rng.randint(70, 170), "work")  # loading at the cut
        haul(t, dpos, rng, 60, gap=spec.get("gap", False))
        arrive = t.t
        t.stop(rng.randint(50, 100), "work")  # unloading at the deposit
        info = dict(zone=z.id, region=z.region, vehicle=vid, deposit=dep_id,
                    registered=registered, arrive=arrive, dpos=dpos, gap=spec.get("gap", False))  # noqa: E501
        if spec.get("handoff"):
            row = pd.read_csv(BORDER_CSV)
            cr = row[row.nume.str.contains(spec["handoff"])].iloc[0]
            cpos = (float(cr.longitudine), float(cr.latitudine))
            t.drive(bearing_pt(dpos, 200, 12), 55)
            t.stop(30)
            vb = new_vehicle(z.county, "log_truck")
            tb = Truck(vb, rng, arrive - timedelta(minutes=35), bearing_pt(dpos, 100, 18), card())
            tb.drive(dpos, 50)
            tb.stop(rng.randint(420, 560), "rest")  # parked overnight, leaves 7-9 h later
            # approach 400 m inside the border, wait at the crossing, then cross
            inward = (25.0 - cpos[0], 45.9 - cpos[1])
            n = math.hypot(*inward)
            dlon, dlat = deg_per_m(cpos[1])
            before = (cpos[0] + inward[0] / n * 400 * dlon, cpos[1] + inward[1] / n * 400 * dlat)
            beyond = (cpos[0] - inward[0] / n * 2500 * dlon, cpos[1] - inward[1] / n * 2500 * dlat)
            haul(tb, before, rng, 62)
            tb.stop(rng.randint(35, 55), "rest")
            tb.drive(beyond, 30)
            tb.stop(25, "rest")
            tacho.extend(tb.points)
            info.update(vehicle_b=vb, border=spec["handoff"])
        else:
            t.drive(bearing_pt(dpos, rng.uniform(0, 360), 15), 55)
            t.stop(30)
        tacho.extend(t.points)
        domestic.append(line_of(t))
        if spec.get("extra_truck"):  # large cut: a second truck loads there a day later
            v2 = new_vehicle(z.county, "trailer")
            t2 = Truck(
                v2, rng, t_start + timedelta(days=1, hours=1), bearing_pt(z.rep, 40, 13), card()
            )
            t2.drive(z.rep, 48)
            t2.stop(rng.randint(120, 175), "work")
            haul(t2, dpos, rng, 58)
            t2.stop(60, "work")
            t2.drive(bearing_pt(dpos, 250, 15), 55)
            tacho.extend(t2.points)
            domestic.append(line_of(t2))
            info["vehicle_2"] = v2
        if not registered:
            deposit_list.append(dict(zone=z.id, deposit=dep_id))
        cases_out.append(info)

    t0s = datetime(2026, 6, 4, 5, 0)
    for i, (name, spec) in enumerate(CASES.items()):
        z = chosen.get(name)
        if z is None:
            continue
        run_case(
            z, spec, t0s + timedelta(days=rng.randint(0, 40) + i // 3, hours=rng.randint(0, 8))
        )

    # ---- background trucks: deposit-to-deposit, never stopping near a loss zone ----------------
    far = [
        i for i in range(len(dep))
        if zone_dist_m(dep_xy[i][0], dep_xy[i][1]) > 3500
    ][:4000]  # fmt: skip
    for k in range(6):
        for _ in range(200):
            i, j = rng.sample(far, 2)
            if 60 <= km(tuple(dep_xy[i]), tuple(dep_xy[j])) <= 140:
                break
        a, b = tuple(dep_xy[i]), tuple(dep_xy[j])
        vid = new_vehicle(county_of(*a), rng.choice(["log_truck", "trailer", "log_truck"]))
        t = Truck(
            vid,
            rng,
            datetime(2026, 6, 8, 4, 0) + timedelta(days=rng.randint(0, 45), hours=k),
            a,
            card(),
        )
        t.stop(rng.randint(25, 45), "work")
        haul(t, b, rng, rng.uniform(55, 68))
        t.stop(rng.randint(30, 60), "work")
        tacho.extend(t.points)
        domestic.append(line_of(t))

    # ---- northern background dataset ----------------------------------------------------------
    north = pd.read_csv(TACHO_NORTH)
    for v in sorted(north.vehicle_id.unique()):
        vehicles.setdefault(v, dict(vehicle_id=v, plate=v, class_="log_truck",
                                    capacity_m3=rng.choice([26, 28, 30]), country="RO"))  # noqa: E501

    # ---- write CSVs ----------------------------------------------------------------------------
    def write(name: str, header: list[str], rows: list[dict]) -> int:
        with (args.out / name).open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        return len(rows)

    counts = {}
    counts["sumal_apv_sintetic.csv"] = write(
        "sumal_apv_sintetic.csv",
        ["permit_id", "emitted_at", "lon", "lat", "volume_m3", "species", "holder", "vehicle_id"],
        permits,
    )
    dep_rows = [
        dict(deposit_id=f"D-{int(r.id_depozit)}", name="", lon=r.lng, lat=r.lat, footprint="",
             registered="true", source=r.source, confidence="")
        for r in dep.itertuples()
    ] + unreg  # fmt: skip
    counts["deposits.csv"] = write(
        "deposits.csv",
        ["deposit_id", "name", "lon", "lat", "footprint", "registered", "source", "confidence"],
        dep_rows,
    )
    counts["vehicles.csv"] = write(
        "vehicles.csv", ["vehicle_id", "plate", "class", "capacity_m3", "country"],
        [dict(v, **{"class": v["class_"]}) for _, v in sorted(vehicles.items())],
    )  # fmt: skip
    t_rows = [dict(p, ts=p["ts"].strftime("%Y-%m-%dT%H:%M:%SZ")) for p in tacho] + north.to_dict(
        "records"
    )
    t_rows.sort(key=lambda r: (r["vehicle_id"], r["ts"]))
    counts["tachograph_sintetic_2026.csv"] = write(
        "tachograph_sintetic_2026.csv",
        ["vehicle_id", "ts", "lon", "lat", "speed_kmh", "heading", "driver_card_id", "activity"],
        t_rows,
    )
    toll_rows = [dict(r, ts=r["ts"].strftime("%Y-%m-%dT%H:%M:%SZ")) for r in tolls]
    toll_rows.sort(key=lambda r: (r["vehicle_id"], r["ts"]))
    counts["toll_ro_sintetic_2026.csv"] = write(
        "toll_ro_sintetic_2026.csv",
        ["vehicle_id", "plate", "gantry_id", "gantry_lon", "gantry_lat", "ts", "road", "direction"],
        toll_rows,
    )

    bc = pd.read_csv(BORDER_CSV)
    bc = bc[bc.nume.str.contains("Rutier")].reset_index(drop=True)
    crossings = [
        dict(crossing_id=f"C-{i + 1:02d}",
             name=r.nume.replace("Punctul de Trecere a Frontierei ", "").replace("Fontierei ", ""),
             lon=r.longitudine, lat=r.latitudine)
        for i, r in enumerate(bc.itertuples())
    ]  # fmt: skip
    counts["border_crossings.csv"] = write(
        "border_crossings.csv", ["crossing_id", "name", "lon", "lat"], crossings
    )
    if args.curated_dir:
        write_borders(args.curated_dir, crossings, domestic)

    # ---- report --------------------------------------------------------------------------------
    print(f"seed={args.seed} out={args.out}")
    for k, v in counts.items():
        print(f"  {k}: {v} rows")
    n = {s: sum(z.status == s for z in zones) for s in ("legal", "partial", "illegal")}
    print("planned classes:", n)
    print("\nILLEGAL / PARTIAL zones (loss_id, status, ha, lon, lat, county, region, iso_m):")
    for z in sorted(chosen.values(), key=lambda z: (z.status, z.region)):
        print(f"  {z.id}  {z.status:8s} {z.ha:6.0f} ha  {z.lon:.4f} {z.lat:.4f}  {z.county:3s} "
              f"{z.region}  iso={z.iso_m:.0f}m")  # fmt: skip
    print("\ntruck cases:")
    for c in cases_out:
        extra = {k: v for k, v in c.items() if k in ("vehicle_b", "vehicle_2", "border", "gap")}
        print(f"  {c['zone']} {c['region']}: {c['vehicle']} -> {c['deposit']} "
              f"(registered={c['registered']}) arrive {c['arrive']:%m-%d %H:%M} {extra}")  # noqa: E501

    # sanity: coverage per class with the pipeline's own maths + illegal clearance
    pts = [(p["lon"], p["lat"]) for p in permits]
    for z in zones:
        near = [q for q in pts if abs(q[0] - z.lon) < 0.05 and abs(q[1] - z.lat) < 0.05]
        cov = circles_cover(z, near)
        want = z.status
        got = "legal" if cov >= 0.5 else ("partial" if cov > 0 else "illegal")
        if got != want:
            print(f"!! {z.id} planned {want} but coverage {cov:.2f} -> {got}", file=sys.stderr)
    return 0


# ----------------------------------------------------------------------------- D7 border data
OUTLINE = [  # crude clockwise Romania outline (lon, lat), good enough for crossing detection
    (22.88, 47.95), (23.00, 48.00), (23.40, 47.98), (23.76, 47.985), (24.20, 47.95),
    (24.65, 47.95), (25.10, 47.90), (25.55, 47.95), (25.95, 48.15), (26.40, 48.26),
    (26.80, 48.25), (27.22, 47.84), (27.62, 47.32), (27.78, 47.20), (28.14, 46.79),
    (28.10, 46.25), (28.12, 45.92), (28.19, 45.47), (28.45, 45.45), (29.00, 45.40),
    (29.60, 45.45), (29.75, 45.20), (29.65, 44.80), (29.00, 44.60), (28.90, 44.40),
    (28.70, 44.00), (28.58, 43.75), (28.20, 43.75), (27.90, 43.90), (27.27, 44.12),
    (26.60, 43.95), (25.97, 43.85), (25.50, 43.68), (24.50, 43.70), (23.50, 43.80),
    (22.93, 43.99), (22.80, 44.25), (22.65, 44.62), (22.40, 44.72), (21.90, 44.65),
    (21.56, 44.90), (21.27, 45.23), (20.90, 45.45), (20.70, 45.75), (20.36, 46.00),
    (20.26, 46.10), (20.75, 46.17), (21.15, 46.30), (21.35, 46.50), (21.55, 46.75),
    (21.85, 47.00), (22.00, 47.50), (22.35, 47.80),
]  # fmt: skip


def write_borders(curated: Path, crossings: list[dict], domestic: list[LineString]) -> None:
    import duckdb

    curated.mkdir(parents=True, exist_ok=True)
    ring = list(OUTLINE)
    for c in crossings:  # make the outline pass through nearby road crossings
        line = LineString(ring + [ring[0]])
        p = Point(c["lon"], c["lat"])
        if line.distance(p) * M_DEG / 1000 > 25:
            continue
        s = line.project(p)
        acc, idx = 0.0, 0
        for i in range(len(ring)):
            a, b = ring[i], ring[(i + 1) % len(ring)]
            seg = math.hypot(b[0] - a[0], b[1] - a[1])
            if acc + seg >= s:
                idx = i + 1
                break
            acc += seg
        ring.insert(idx, (c["lon"], c["lat"]))
    # the outline is crude: keep the planted domestic hauls inside it (no phantom border events)
    poly = Polygon(ring).buffer(0).union(unary_union([ln.buffer(0.015) for ln in domestic]))
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial")
    con.execute(
        f"COPY (SELECT 'RO' AS border_id, 'Romania (approx)' AS name, ST_GeomFromText(?) AS geom) "
        f"TO '{(curated / 'borders.parquet').as_posix()}' (FORMAT parquet)",
        [poly.wkt],
    )
    df = pd.DataFrame(crossings)  # noqa: F841 (registered with duckdb by name)
    con.execute(
        f"COPY (SELECT crossing_id, name, lon, lat, ST_Point(lon, lat) AS geom FROM df) "
        f"TO '{(curated / 'border_crossings.parquet').as_posix()}' (FORMAT parquet)"
    )
    con.close()


if __name__ == "__main__":
    raise SystemExit(main())

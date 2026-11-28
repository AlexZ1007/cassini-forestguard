"""Zone lookup on simulated data (P2.x, P3.x, P4.x, P5.6): known answers from expected.json."""

from __future__ import annotations

import json
import math
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest

from forestguard.config import get_settings
from forestguard.pipeline.simulated import simulate
from forestguard.pipeline.zone_lookup import (
    StoreLookups,
    lookup_all,
    lookup_zone,
    read_loss_areas,
    to_laea,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sim" / "expected.json"
OUTPUTS = [
    "s2_risk_zones", "s2_classified", "s3_candidates", "s3_toll_checks", "s4_stops",
    "s4_handoffs", "s4_hops", "s4_border_events",
]  # fmt: skip


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    root = tmp_path_factory.mktemp("sim")
    expected = simulate(root / "data", root / "run")
    reports = lookup_all(root / "data", root / "run")
    return {"root": root, "expected": expected, "reports": {r.zone.loss_id: r for r in reports}}


def test_projection_matches_duckdb():
    con = duckdb.connect()
    con.execute("LOAD spatial")
    x, y = con.execute(
        "SELECT ST_X(g), ST_Y(g) FROM (SELECT ST_Transform(ST_Point(24.3, 47.65), 'EPSG:4326',"
        " 'EPSG:3035', always_xy := true) AS g)"
    ).fetchone()
    px, py = to_laea(24.3, 47.65)
    assert math.hypot(px - x, py - y) < 0.01


def test_expected_json_is_golden(sim):
    assert sim["expected"] == json.loads(FIXTURE.read_text())


def test_classification_and_permits(sim):  # P2.1-P2.6
    for lid, exp in sim["expected"]["zones"].items():
        r = sim["reports"][lid]
        lo, hi = exp["coverage_range"]
        assert r.classification == exp["classification"], lid
        assert lo <= r.coverage <= hi, lid
        assert r.permit_ids == exp["permit_ids"], lid


def test_candidates_and_flags(sim):  # P3.1-P3.7
    for lid, exp in sim["expected"]["zones"].items():
        r = sim["reports"][lid]
        found = {c.vehicle_id: c for c in r.candidates}
        assert set(found) == set(exp["candidates"]), lid
        assert not set(found) & set(exp["not_candidates"]), lid
        for vid, e in exp["candidates"].items():
            c = found[vid]
            assert c.tamper_flag == e["tamper_flag"]
            assert c.toll_consistency == e["toll_consistency"]
            assert c.n_gaps == e["n_gaps"]
            assert c.route_ts[0] == c.stop_start  # route starts at the zone stop (P3.4)
            assert c.vehicle_class and c.capacity_m3  # registry enrichment


def test_tamper_case_evidence(sim):  # P3.6, D-S3(c)
    checks = [c for c in sim["reports"]["LA-003"].toll_checks if c.vehicle_id == "V-C1"]
    toll = {c.gantry_id: c for c in checks if c.check_type == "toll"}
    assert toll["G-03"].matched is True
    assert toll["G-02"].matched is False and toll["G-02"].nearest_dist_m is None
    (gap,) = [c for c in checks if c.check_type == "gap"]
    assert gap.gap_min > get_settings().stage3.GAP_MAX_MIN


def test_stops_and_deposits(sim):  # P4.1
    for lid, exp in sim["expected"]["zones"].items():
        stops = sim["reports"][lid].stops
        for vid, e in exp["candidates"].items():
            mine = sorted(
                (s for s in stops if s.vehicle_id == vid and s.hop == 0), key=lambda s: s.stop_idx
            )
            assert [s.kind for s in mine] == e["stop_kinds"]
            assert mine[0].at_zone and not any(s.at_zone for s in mine[1:])
            deposits = [
                {"deposit_id": s.deposit_id, "registered": s.deposit_registered}
                for s in mine
                if s.kind == "deposit"
            ]
            assert deposits == e["deposit_stops"]


def test_handoffs(sim):  # P4.3-P4.4, D-S3(a)
    for lid, exp in sim["expected"]["zones"].items():
        hand = sim["reports"][lid].handoffs
        want = [v for e in exp["candidates"].values() for v in e["handoffs"]]
        assert [h.to_vehicle_id for h in hand] == want, lid
        assert not {h.to_vehicle_id for h in hand} & set(exp["not_handoffs"]), lid
    window_h = get_settings().stage4.HANDOFF_WINDOW_H
    for h in sim["reports"]["LA-001"].handoffs:
        assert 0 <= h.delta_h <= window_h
        assert h.score == pytest.approx(
            math.exp(-h.delta_h / get_settings().stage4.HANDOFF_DECAY_H) * h.class_weight
        )
    truck, van = sim["reports"]["LA-001"].handoffs
    assert (truck.to_vehicle_class, van.to_vehicle_class) == ("log_truck", "van")
    assert truck.score > van.score


def test_border_stop_classification(sim):  # P4.1 border
    stops = sim["reports"]["LA-001"].stops
    (border,) = [s for s in stops if s.kind == "border"]
    assert (border.vehicle_id, border.crossing_id) == ("V-A2", "C-01")
    assert border.crossing_dist_m <= get_settings().stage4.BORDER_MATCH_M
    assert border.crossing_name == "Sighetu Marmatiei - Solotvyno"
    for lid in ("LA-002", "LA-003"):
        assert not [s for s in sim["reports"][lid].stops if s.kind == "border"]


def test_border_events(sim):  # P4.2
    for lid, exp in sim["expected"]["zones"].items():
        events = sim["reports"][lid].border_events
        got = [
            {"vehicle_id": e.vehicle_id, "crossing_id": e.crossing_id, "direction": e.direction}
            for e in events
        ]
        assert got == exp["border_events"], lid
    (e,) = sim["reports"]["LA-001"].border_events
    customs = next(s for s in sim["reports"]["LA-001"].stops if s.kind == "border")
    assert e.ts > customs.end  # crosses after leaving customs
    assert 47.95 < e.lat < 47.96 and e.crossing_dist_m < 1000
    route = next(c for c in sim["reports"]["LA-001"].hops if c.vehicle_id == "V-A2")
    assert e.route_id == route.route_id and e.hop == 1
    i = next(i for i, t in enumerate(route.route_ts) if t > e.ts)
    assert route.route_ts[i - 1] <= e.ts <= route.route_ts[i]  # interpolated between vertices


def test_multi_hop_routes(sim):  # ARCHITECTURE 4 stage 4 step 3
    for lid, exp in sim["expected"]["zones"].items():
        r = sim["reports"][lid]
        hops = {c.vehicle_id: c for c in r.hops}
        assert set(hops) == set(exp["hops"]), lid
        for vid, e in exp["hops"].items():
            c = hops[vid]
            assert (c.hop, c.from_deposit_id) == (e["hop"], e["from_deposit_id"])
            assert c.tamper_flag == e["tamper_flag"]
            assert c.toll_consistency == e["toll_consistency"]
            assert c.vehicle_class  # registry enrichment for hops too
            mine = sorted(
                (s for s in r.stops if s.route_id == c.route_id), key=lambda s: s.stop_idx
            )
            assert [s.kind for s in mine] == e["stop_kinds"]
            assert mine[0].at_start and not mine[0].at_zone
            crossings = [s.crossing_id for s in mine if s.kind == "border"]
            assert crossings == e["border_crossing_ids"]
    by_to = {h.to_vehicle_id: h for h in sim["reports"]["LA-001"].handoffs}
    hops = {c.vehicle_id: c for c in sim["reports"]["LA-001"].hops}
    v_a1 = sim["reports"]["LA-001"].candidates[0]
    for vid in ("V-A2", "V-A3"):
        assert by_to[vid].to_route_id == hops[vid].route_id
        assert by_to[vid].from_route_id == v_a1.route_id and by_to[vid].hop == 1


def test_missing_border_data_is_harmless(sim, tmp_path):  # D7 optional
    import shutil

    data = tmp_path / "data"
    shutil.copytree(sim["root"] / "data", data)
    (data / "curated" / "borders.parquet").unlink()
    (data / "curated" / "border_crossings.parquet").unlink()
    zone = next(z for z in read_loss_areas(sim["root"] / "run" / "s1_loss_areas.parquet")
                if z.loss_id == "LA-001")  # fmt: skip
    lookups = StoreLookups(data)
    try:
        assert lookups.border_geometry() is None
        assert lookups.border_crossings_near(zone.geom, 1e6) == []
        r = lookup_zone(zone, lookups, get_settings())
    finally:
        lookups.close()
    assert not r.border_events and not [s for s in r.stops if s.kind == "border"]
    assert {c.vehicle_id for c in r.hops} == {"V-A2", "V-A3"}


def test_store_border_helpers(sim):  # D7 lookups in store/duck.py
    from shapely import wkt
    from shapely.geometry import Point

    from forestguard.store import duck

    con = duck.connect(sim["root"] / "data")
    try:
        near = duck.border_crossings_near(con, Point(23.89, 47.948), 1000).to_pylist()
        assert [r["crossing_id"] for r in near] == ["C-01"] and near[0]["distance_m"] < 300
        assert duck.border_crossings_near(con, Point(24.3, 47.65), 1000).num_rows == 0
        far = duck.border_crossings_near(con, Point(23.75, 47.955), 50_000).column("crossing_id")
        assert far.to_pylist() == ["C-02", "C-01"]  # ordered by distance
        (b,) = duck.border_geometry(con).to_pylist()
        assert b["border_id"] == "RO" and wkt.loads(b["geom_wkt"]).covers(Point(24.3, 47.65))
    finally:
        con.close()


def test_legal_zone_produces_no_risk_zone(sim):  # P2.5
    legal = sim["reports"]["LA-004"]
    assert not legal.is_risk_zone
    assert not (legal.candidates or legal.toll_checks or legal.stops or legal.handoffs)
    run = sim["root"] / "run"
    risk = pq.read_table(run / "s2_risk_zones.parquet").to_pydict()
    assert sorted(risk["loss_id"]) == ["LA-001", "LA-002", "LA-003", "LA-005"]
    classified = pq.read_table(run / "s2_classified.parquet").to_pydict()
    assert "legal" in classified["classification"]
    for name in OUTPUTS[2:]:
        assert "LA-004" not in pq.read_table(run / f"{name}.parquet").to_pydict()["loss_id"]


def test_output_files(sim):
    run = sim["root"] / "run"
    for name in OUTPUTS:
        assert (run / f"{name}.parquet").exists(), name
    cand = pq.read_table(run / "s3_candidates.parquet")
    assert cand.num_rows == 3
    assert {"loss_id", "vehicle_id", "route_wkt", "route_ts", "toll_consistency",
            "tamper_flag"} <= set(cand.column_names)  # fmt: skip
    assert pq.read_table(run / "s4_handoffs.parquet").num_rows == 2


def test_lookup_zone_single(sim):
    lookups = StoreLookups(sim["root"] / "data")
    try:
        zone = next(z for z in read_loss_areas(sim["root"] / "run" / "s1_loss_areas.parquet")
                    if z.loss_id == "LA-002")  # fmt: skip
        r = lookup_zone(zone, lookups, get_settings())
    finally:
        lookups.close()
    assert r.classification == "partial" and [c.vehicle_id for c in r.candidates] == ["V-B1"]


def test_deterministic(sim, tmp_path):  # P5.6
    simulate(tmp_path / "data", tmp_path / "run")
    lookup_all(tmp_path / "data", tmp_path / "run")
    for name in OUTPUTS:
        a = pq.read_table(sim["root"] / "run" / f"{name}.parquet")
        b = pq.read_table(tmp_path / "run" / f"{name}.parquet")
        assert a.equals(b), name
    tacho = "data/curated/tachograph"
    a = pq.read_table(sim["root"] / tacho)
    b = pq.read_table(tmp_path / tacho)
    assert a.equals(b)


def test_cli_simulate_then_stage(tmp_path):
    """B2: ``forestguard simulate`` + ``forestguard stage 2`` write the stage 2-4 files."""
    from typer.testing import CliRunner

    from forestguard.cli import app

    runner = CliRunner()
    data, run = str(tmp_path / "data"), str(tmp_path / "run")
    out = runner.invoke(app, ["simulate", "--run-dir", run, "--data-dir", data])
    assert out.exit_code == 0, out.output
    out = runner.invoke(app, ["stage", "2", "--run-dir", run, "--data-dir", data])
    assert out.exit_code == 0, out.output
    for name in OUTPUTS:
        assert (tmp_path / "run" / f"{name}.parquet").exists()
    risk = pq.read_table(tmp_path / "run" / "s2_risk_zones.parquet").column("loss_id").to_pylist()
    assert sorted(risk) == ["LA-001", "LA-002", "LA-003", "LA-005"]
    out = runner.invoke(app, ["stage", "1", "--run-dir", run, "--data-dir", data])
    assert out.exit_code == 1  # stage 1 not implemented yet

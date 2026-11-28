"""Stage 5 on simulated data: journeys, cases, severity (P5.1-P5.6, SPECS 6 points 1-2)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from forestguard.config import get_settings
from forestguard.pipeline import s5_journey
from forestguard.pipeline.simulated import EXPECTED, simulate
from forestguard.pipeline.zone_lookup import lookup_all


def _run(root: Path) -> None:
    simulate(root / "data", root / "run")
    lookup_all(root / "data", root / "run")
    s5_journey.run(root / "run", root / "data")


@pytest.fixture(scope="module")
def sim(tmp_path_factory):
    root = tmp_path_factory.mktemp("s5")
    _run(root)
    run = root / "run"
    cases = pq.read_table(run / "s5_cases.parquet").to_pylist()
    legs = pq.read_table(run / "s5_journeys.parquet").to_pylist()
    return {
        "root": root,
        "expected": EXPECTED["zones"],
        "cases": {c["loss_id"]: c for c in cases},
        "case_order": [c["loss_id"] for c in cases],
        "legs": legs,
    }


def best_legs(sim, loss_id: str) -> list[dict]:
    rows = [r for r in sim["legs"] if r["loss_id"] == loss_id and r["journey_rank"] == 1]
    return sorted(rows, key=lambda r: r["leg_idx"])


def test_one_case_per_risk_zone(sim):  # P5.4, SPECS 6.2
    assert sorted(sim["cases"]) == ["LA-001", "LA-002", "LA-003", "LA-005"]
    assert "LA-004" not in {r["loss_id"] for r in sim["legs"]}  # legal: no case, no journey


def test_expected_journeys(sim):  # SPECS 6.1
    for lid, exp in sim["expected"].items():
        want = exp["case"]
        if want is None:
            continue
        legs = best_legs(sim, lid)
        if want["journey_nodes"] is None:
            assert legs == [] and sim["cases"][lid]["n_journeys"] == 0, lid
            continue
        nodes = [legs[0]["from_node"]] + [g["to_node"] for g in legs]
        assert nodes == want["journey_nodes"], lid
        assert [g["vehicle_id"] for g in legs] == want["journey_vehicles"], lid


def test_scenario_a_handoff_and_border(sim):  # D-S3(a): zone -> V-A1 -> D-001 -> V-A2 -> border
    first, second = best_legs(sim, "LA-001")
    assert first["handoff"] is None and second["handoff"]["from_vehicle"] == "V-A1"
    assert second["handoff"]["to_vehicle"] == "V-A2"
    assert second["handoff"]["deposit_id"] == "D-001"
    assert second["dep_ts"] >= first["arr_ts"]  # time moves forward (P5.2)
    (event,) = second["border_events"]
    assert event["name"] == "Sighetu Marmatiei - Solotvyno" and event["vehicle_id"] == "V-A2"
    assert event["direction"] == "exit" and second["arr_ts"] == event["ts"]
    assert second["path"][-1]["ts"] == event["ts"]  # leg path ends at the crossing
    assert [s["kind"] for s in second["stops"]] == ["deposit", "border"]
    case = sim["cases"]["LA-001"]
    assert case["border_crossed"] and case["n_border_crossings"] == 1
    assert case["vehicle_ids"] == ["V-A1", "V-A2"]  # V-A3 (van) is not on the journey
    assert case["n_journeys"] == 1  # V-A3's route never reaches a deposit or the border
    assert case["deposit_ids"] == ["D-001"]


def test_scenario_b_unregistered_deposit(sim):  # D-S3(b)
    case = sim["cases"]["LA-002"]
    (leg,) = best_legs(sim, "LA-002")
    assert leg["to_node"] == "deposit:D-002" and leg["stops"][-1]["deposit_registered"] is False
    assert (
        case["unregistered_deposit"]
        and json.loads(case["score_breakdown"])["unregistered_deposit"] > 0
    )
    assert case["classification"] == "partial" and case["permit_ids"] == ["P-B1"]
    assert case["permits"][0]["permit_id"] == "P-B1"


def test_scenario_c_tamper(sim):  # D-S3(c)
    case = sim["cases"]["LA-003"]
    assert case["tamper_flag"] and json.loads(case["score_breakdown"])["tamper_flag"] > 0
    (leg,) = best_legs(sim, "LA-003")
    assert leg["toll_consistency"] == 0.5 and leg["toll_score"] == 0.5


def test_nonzero_factors(sim):  # P5.5: each scenario raises exactly its factors
    for lid, exp in sim["expected"].items():
        if exp["case"] is None:
            continue
        breakdown = json.loads(sim["cases"][lid]["score_breakdown"])
        assert sorted(f for f, v in breakdown.items() if v > 0) == sorted(exp["case"]["factors"]), (
            lid
        )


def test_severity_range_order_and_breakdown(sim):  # P5.5
    sev = {lid: c["severity"] for lid, c in sim["cases"].items()}
    assert all(0 <= s <= 100 for s in sev.values())
    assert sev["LA-001"] > sev["LA-003"] > sev["LA-002"] > sev["LA-005"]
    assert sim["case_order"] == sorted(sev, key=lambda lid: -sev[lid])  # file sorted by severity
    for c in sim["cases"].values():
        breakdown = json.loads(c["score_breakdown"])
        assert list(breakdown) == list(s5_journey.FACTORS)
        assert sum(breakdown.values()) == c["severity"]
        factors = json.loads(c["score_factors"])
        assert all(0.0 <= f["value"] <= 1.0 for f in factors.values())


def test_edge_and_journey_confidence(sim):  # P5.3
    c5, c4 = get_settings().stage5, get_settings().stage4
    w = c5.edge_weights
    first, second = best_legs(sim, "LA-001")
    for leg in (first, second):
        expect = (
            w.stop_duration * leg["stop_duration_score"]
            + w.toll_consistency * leg["toll_score"]
            + w.handoff * leg["handoff_score"]
        ) / (w.stop_duration + w.toll_consistency + w.handoff)
        assert leg["confidence"] == pytest.approx(expect)
        assert 0 <= leg["stop_duration_score"] <= 1
    assert first["handoff_score"] == c4.class_weights["log_truck"]  # no hand-off on leg 1
    h = second["handoff"]
    assert second["handoff_score"] == pytest.approx(math.exp(-h["delta_h"] / c4.HANDOFF_DECAY_H))
    assert first["journey_confidence"] == pytest.approx(first["confidence"] * second["confidence"])
    assert sim["cases"]["LA-001"]["journey_confidence"] == first["journey_confidence"]
    (b,) = best_legs(sim, "LA-002")
    assert b["toll_consistency"] is None and b["toll_score"] == c5.TOLL_CONSISTENCY_MISSING
    assert all(r["journey_confidence"] >= c5.MIN_JOURNEY_CONF for r in sim["legs"])


def test_search_limits(sim):  # P5.2: MIN_JOURNEY_CONF and MAX_HOPS stop the expansion
    cfg = get_settings()
    run = sim["root"] / "run"
    tight = cfg.model_copy(deep=True)
    tight.stage5.MIN_JOURNEY_CONF = 0.9  # V-A2's leg (~0.83) is pruned
    cases, legs = s5_journey.compute(run, tight)
    a = [g for g in legs if g["loss_id"] == "LA-001"]
    assert [g["to_node"] for g in a] == ["deposit:D-001"]
    assert {c["loss_id"] for c in cases if c["n_journeys"] == 0} == {"LA-002", "LA-003", "LA-005"}
    one = cfg.model_copy(deep=True)
    one.stage5.MAX_HOPS = 1  # stop at the first deposit
    _, legs = s5_journey.compute(run, one)
    assert [g["to_node"] for g in legs if g["loss_id"] == "LA-001"] == ["deposit:D-001"]


def test_severity_points_rounding():  # largest remainder keeps the sum exact
    c5 = get_settings().stage5
    values = dict.fromkeys(s5_journey.FACTORS, 0.333)
    sev, points = s5_journey.severity_points(values, c5)
    assert sev == round(33.3) and sum(points.values()) == sev
    sev, points = s5_journey.severity_points(dict.fromkeys(s5_journey.FACTORS, 1.0), c5)
    assert sev == 100 and sum(points.values()) == 100


def test_rows_map_onto_api_schemas(sim):  # API contract: no recomputation needed
    from forestguard.api.schemas import (
        BorderEvent,
        CaseSummary,
        CaseVehicle,
        Handoff,
        Journey,
        Kpis,
        Leg,
        Stop,
        TimedPoint,
    )

    summaries = [
        CaseSummary(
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
        for c in sim["cases"].values()
    ]
    assert len(summaries) == 4
    cases = list(sim["cases"].values())
    kpis = Kpis(
        illegal_ha=sum(c["area_ha"] for c in cases if c["classification"] == "illegal"),
        open_cases=len(cases),
        vehicles_involved=len({v for c in cases for v in c["vehicle_ids"]}),
        border_crossings=sum(c["n_border_crossings"] for c in cases),
    )
    assert (kpis.vehicles_involved, kpis.border_crossings) == (4, 1)
    for v in sim["cases"]["LA-001"]["vehicles"]:
        CaseVehicle(**{k: v[k] for k in CaseVehicle.model_fields})
    legs = best_legs(sim, "LA-001")
    journey = Journey(
        case_id=legs[0]["case_id"],
        confidence=legs[0]["journey_confidence"],
        legs=[
            Leg(
                **{k: g[k] for k in ("vehicle_id", "from_node", "to_node", "dep_ts", "arr_ts")},
                confidence=g["confidence"],
                path=[TimedPoint(**p) for p in g["path"]],
            )
            for g in legs
        ],
        stops=[Stop(**{k: s[k] for k in Stop.model_fields}) for g in legs for s in g["stops"]],
        handoffs=[
            Handoff(**{k: g["handoff"][k] for k in Handoff.model_fields})
            for g in legs
            if g["handoff"]
        ],
        border_events=[
            BorderEvent(**{k: e[k] for k in BorderEvent.model_fields})
            for g in legs
            for e in g["border_events"]
        ],
    )
    assert len(journey.legs) == 2 and len(journey.handoffs) == 1
    assert len(journey.border_events) == 1


def test_deterministic(sim, tmp_path):  # P5.6
    _run(tmp_path)
    for name in ("s5_cases", "s5_journeys"):
        a = pq.read_table(sim["root"] / "run" / f"{name}.parquet")
        b = pq.read_table(tmp_path / "run" / f"{name}.parquet")
        assert a.equals(b), name


def test_cli_stage5_alone(tmp_path):  # B2: stage 5 runs alone from the run folder
    from typer.testing import CliRunner

    from forestguard.cli import app

    runner = CliRunner()
    data, run = str(tmp_path / "data"), str(tmp_path / "run")
    assert runner.invoke(app, ["simulate", "--run-dir", run, "--data-dir", data]).exit_code == 0
    assert runner.invoke(app, ["stage", "2", "--run-dir", run, "--data-dir", data]).exit_code == 0
    out = runner.invoke(app, ["stage", "5", "--run-dir", run, "--data-dir", data])
    assert out.exit_code == 0, out.output
    cases = pq.read_table(tmp_path / "run" / "s5_cases.parquet")
    assert sorted(cases.column("loss_id").to_pylist()) == ["LA-001", "LA-002", "LA-003", "LA-005"]
    assert (tmp_path / "run" / "s5_journeys.parquet").exists()


def test_stage5_needs_stage2(tmp_path):
    with pytest.raises(FileNotFoundError, match="stage 2"):
        s5_journey.run(tmp_path, tmp_path)

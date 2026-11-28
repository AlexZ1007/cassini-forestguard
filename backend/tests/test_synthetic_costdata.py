"""Tests for the synthetic cost-data generator (scripts/gen_synthetic_costdata.py)."""

import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "gen_synthetic_costdata.py"
REAL = (
    Path(__file__).resolve().parents[2]
    / "data/costdata/60_datasets/cd-c125283c5f34/observations_all.parquet"
)


def _load():
    spec = importlib.util.spec_from_file_location("gen_synthetic_costdata", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(out, n, seed=42, real=None):
    args = ["--n", str(n), "--seed", str(seed), "--out", str(out)]
    if real is not None:
        args += ["--real", str(real)]
    return _load().main(args)


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    out = tmp_path_factory.mktemp("syn_full")
    assert _run(out, 1500, real=REAL if REAL.exists() else None) == 0
    return out


def test_row_count_and_files(full):
    df = pd.read_parquet(full / "synthetic_all.parquet")
    assert len(df) == 1500
    train = pd.read_parquet(full / "train.parquet")
    ev = pd.read_parquet(full / "eval.parquet")
    assert len(train) + len(ev) == 1500
    assert set(df["split"]) <= {"train", "test"}
    assert (df["is_synthetic"]).all()
    assert (df["generator_version"] == "syn-v1").all()
    assert (df["group_os"] == df["os_key"]).all()
    assert df["os_key"].nunique() == 60
    assert df["ds_key"].nunique() == 6
    cfg = json.loads((full / "generator_config.json").read_text())
    assert cfg["n"] == 1500 and (full / "calibration.md").exists()


def test_determinism(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert _run(a, 300) == 0 and _run(b, 300) == 0
    for name in ["synthetic_all.parquet", "train.parquet", "eval.parquet"]:
        pd.testing.assert_frame_equal(pd.read_parquet(a / name), pd.read_parquet(b / name))
    assert (a / "generator_config.json").read_bytes() == (b / "generator_config.json").read_bytes()
    # different seed differs
    c = tmp_path / "c"
    assert _run(c, 300, seed=7) == 0
    assert not pd.read_parquet(a / "synthetic_all.parquet")["target_exploitation"].equals(
        pd.read_parquet(c / "synthetic_all.parquet")["target_exploitation"]
    )


def test_no_group_overlap(full):
    train = pd.read_parquet(full / "train.parquet")
    ev = pd.read_parquet(full / "eval.parquet")
    assert not set(train["os_key"]) & set(ev["os_key"])
    assert (train["split"] == "train").all() and (ev["split"] == "test").all()
    assert set(train["cv_fold"].dropna().unique()) <= {0.0, 1.0, 2.0, 3.0, 4.0}
    assert train["cv_fold"].notna().all()
    # each district sits in exactly one fold
    assert train.groupby("os_key")["cv_fold"].nunique().max() == 1


def test_ranges(full):
    df = pd.read_parquet(full / "synthetic_all.parquet")
    assert df["harvest_year"].between(2011, 2026).all()
    assert df["apv_area_ha"].between(0.2, 40).all()
    assert df["mean_tree_volume_m3"].dropna().between(0.05, 3).all()
    assert df["extraction_distance_m"].dropna().between(100, 2000).all()
    assert df["skidding_distance_class_m"].dropna().between(150.5, 1875.5).all()
    assert df["target_exploitation"].between(20, 600).all()
    assert (df["target_exploitation"] == df["exploit_cost_ron_m3_real"]).all()
    assert (df["target_transport"] == df["transport_cost_ron_m3_real"]).all()
    assert (df["target_exploitation_noiseless"] > 0).all()
    assert (df["vmt_lei_m3"] > df["exploit_cost_ron_m3_nominal"]).all()
    assert (df["apv_price_lei_m3"] > 0).all()
    # nothing missing was filled with zero
    for c in ["mean_tree_volume_m3", "extraction_distance_m", "agg_slope_mean", "share_beech"]:
        assert (df[c].dropna() > 0).all() or c.startswith("share")
        assert df[c].isna().mean() > 0.05
    m24 = df[df["harvest_year"].isin([2024, 2025])]["exploit_cost_ron_m3_nominal"].median()
    assert 130 <= m24 <= 160


def test_net_le_gross(full):
    df = pd.read_parquet(full / "synthetic_all.parquet")
    assert (df["volume_net_m3"] <= df["volume_gross_m3"]).all()
    assert (df["volume_net_m3"] > 0).all()


def test_species_shares_sum_to_one(full):
    df = pd.read_parquet(full / "synthetic_all.parquet")
    cols = [
        "share_resinous", "share_beech", "share_oak", "share_other_hardwood",
        "share_softwood_broadleaf",
    ]  # fmt: skip
    present = df[cols].dropna(how="all")
    assert len(present) > 0
    assert np.allclose(present.sum(axis=1), 1.0, atol=1e-6)
    # null as a block
    assert (df[cols].isna().sum(axis=1).isin([0, 5])).all()


@pytest.mark.skipif(not REAL.exists(), reason="real parquet not available")
def test_calibration_against_real(full):
    assert "real fisa" in (full / "calibration.md").read_text(encoding="utf-8")

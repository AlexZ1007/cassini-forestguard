"""Cost model tests (docs/COST_MODEL_PLAN.md section 8). Offline, synthetic data under tmp only."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import rasterio
from fastapi.testclient import TestClient
from rasterio.transform import from_origin
from rasterio.warp import transform_geom
from shapely.geometry import shape
from typer.testing import CliRunner

from forestguard.api.main import app
from forestguard.costdata import config as cdconfig
from forestguard.costdata.dem import DemSource
from forestguard.costdata.stages.build import TERRAIN_COLS, X_COLUMNS
from forestguard.costdata.stages.terrain import terrain_features
from forestguard.costmodel import config as cmconfig
from forestguard.costmodel import evaluate, features, inference, registry
from forestguard.costmodel.cli import app as cm_app
from forestguard.costmodel.config import CostModelConfig
from forestguard.costmodel.model import CostModel
from forestguard.costmodel.train import (
    InsufficientDataError,
    load_training_table,
    train,
)

BACKEND = Path(__file__).resolve().parents[1]

# --- synthetic dataset ------------------------------------------------------------------------

AGG = [f"agg_{c}" for c in TERRAIN_COLS] + ["agg_area_ha"]
OTHER_TARGET_COL = "transport_cost_ron_m3_nominal"


def make_schema() -> list[dict]:
    """A schema like build.py writes, incl. role-F columns that must still be excluded."""
    cols = [
        ("obs_id", "string", "M"),
        ("os_key", "string", "F"),  # blocked even though role F
        ("group_os", "string", "M"),
        ("split", "string", "M"),
        ("cv_fold", "double", "M"),
        ("sample_weight_dedup", "double", "M"),
        ("ds_code", "string", "F"),
        ("dominant_species", "string", "F"),
        ("harvest_year", "int64", "F"),
        ("volume_net_m3", "double", "F"),
        ("extraction_distance_m", "double", "F"),
        ("vmt_lei_m3", "double", "F"),  # blocked
        ("volume_basis", "string", "F"),  # blocked
        (OTHER_TARGET_COL, "double", "F"),  # the other task's target, must never be a feature
        ("n_ua_matched", "int64", "Q"),
        ("exploitation_flags", "list<item: string>", "Q"),
        ("deviz_total_lei", "double", "X"),
        ("cost_components_json", "string", "X"),
        ("target_exploitation", "double", "T"),
        *[(c, "double", "F") for c in AGG],
    ]
    return [{"name": n, "type": t, "role": r} for n, t, r in cols]


def make_rows(n: int, districts: int, seed: int = 0, test_districts: int = 2) -> pd.DataFrame:
    """Cost rises with slope and extraction distance; log-normal noise."""
    rng = np.random.default_rng(seed)
    d = np.arange(n) % districts
    slope = rng.uniform(5, 35, n)
    dist = rng.uniform(200, 2000, n)
    cost = np.exp(np.log(40) + 0.03 * slope + 0.0004 * dist + rng.normal(0, 0.08, n))
    df = pd.DataFrame(
        {
            "obs_id": [f"obs{i:04d}" for i in range(n)],
            "os_key": [f"os{k}" for k in d],
            "group_os": [f"os{k}" for k in d],
            "split": np.where(d >= districts - test_districts, "test", "train"),
            "cv_fold": np.where(d >= districts - test_districts, np.nan, d % 5).astype(float),
            "sample_weight_dedup": 1.0,
            "ds_code": [f"D{k % 4}" for k in d],
            "dominant_species": rng.choice(["fag", "molid", None], n),
            "harvest_year": rng.choice([2022, 2023, 2024], n),
            "volume_net_m3": rng.uniform(200, 3000, n),
            "extraction_distance_m": dist,
            "vmt_lei_m3": rng.uniform(100, 300, n),
            "volume_basis": "x",
            OTHER_TARGET_COL: rng.uniform(20, 60, n),
            "n_ua_matched": 1,
            "deviz_total_lei": rng.uniform(1e4, 1e5, n),
            "cost_components_json": "{}",
            "target_exploitation": cost,
            "target": cost,
            "target_nominal": cost,
            "train_eligible": True,
        }
    )
    for c in AGG:
        df[c] = rng.uniform(0, 1, n)
    df["agg_slope_mean"] = slope
    df["agg_elev_mean"] = rng.uniform(200, 4000, n)
    df["agg_area_ha"] = rng.uniform(5, 100, n)
    return df


def write_dataset(
    datasets_dir: Path, version: str, df: pd.DataFrame, schema: list[dict] | None = None
) -> Path:
    d = datasets_dir / version
    d.mkdir(parents=True, exist_ok=True)
    (d / "schema.json").write_text(json.dumps(schema or make_schema()), encoding="utf-8")
    (d / "manifest.json").write_text(
        json.dumps({"version": version, "dem_version": "synthetic", "terrain_version": "t1"}),
        encoding="utf-8",
    )
    df.drop(columns=["target_exploitation"]).to_parquet(d / "train_exploitation.parquet")
    pd.DataFrame(columns=df.columns).to_parquet(d / "train_transport.parquet")
    (datasets_dir / "LATEST").write_text(version, encoding="utf-8")
    return d


def make_cfg(root: Path, **kw) -> CostModelConfig:
    kw.setdefault("hgb_max_iter", 80)  # keep the suite fast
    return CostModelConfig(models_dir=root / "models", datasets_dir=root / "datasets", **kw)


@pytest.fixture(scope="module")
def trained(tmp_path_factory):
    root = tmp_path_factory.mktemp("cm")
    cfg = make_cfg(root)
    write_dataset(cfg.datasets_dir, "cd-synth0000a", make_rows(200, 10))
    res = train("exploitation", cfg, "cd-synth0000a")
    return cfg, res


# --- features ---------------------------------------------------------------------------------


def test_feature_selection_excludes_blocked_columns():
    fs = features.select_features(make_schema(), "exploitation")
    names = set(fs.all)
    roles = {c["name"]: c["role"] for c in make_schema()}
    assert all(roles[n] == "F" for n in names)
    assert not names & X_COLUMNS
    assert not {n for n in roles if roles[n] in ("X", "M", "Q", "T")} & names
    assert not names & {"os_key", "group_os", "vmt_lei_m3", "volume_basis", OTHER_TARGET_COL}
    assert not names & {
        "agg_valid_cell_coverage",
        "agg_nodata_fraction",
        "agg_edge_cell_fraction",
    }
    assert {"ds_code", "dominant_species"} == set(fs.categorical)
    assert "agg_slope_mean" in fs.numeric and "extraction_distance_m" in fs.numeric
    # the transport task must exclude the exploitation target column instead
    sch = make_schema() + [{"name": "exploit_cost_ron_m3_real", "type": "double", "role": "F"}]
    assert "exploit_cost_ron_m3_real" not in features.select_features(sch, "transport").all


def test_build_frame_keeps_missing_as_nan():
    fs = features.FeatureSet(("a", "b"), ("c",))
    out = features.build_frame([{"a": 1.0}], fs)
    assert np.isnan(out["b"].iloc[0]) and pd.isna(out["c"].iloc[0])
    assert out["a"].iloc[0] == 1.0


# --- training ---------------------------------------------------------------------------------


def test_train_end_to_end(trained):
    cfg, res = trained
    d = res.model_dir
    assert d.parent == cfg.models_dir
    assert res.model_id.startswith("cm-exploitation-") and not res.insufficient_data
    for name in (
        "model.joblib",
        "model_card.json",
        "metrics.json",
        "predictions_cv.parquet",
        "predictions_test.parquet",
        "REPORT.md",
    ):
        assert (d / name).is_file(), name
    plots = {p.stem for p in (d / "plots").glob("*.png")}
    assert {
        "predicted_vs_actual_cv",
        "predicted_vs_actual_test",
        "residuals_vs_predicted",
        "feature_importance",
        "interval_calibration",
        "error_by_ds_code",
    } <= plots
    metrics = json.loads((d / "metrics.json").read_text())
    assert res.selected != "baseline_median"
    assert set(metrics["candidates"]) == {"baseline_median", "ridge", "hgb"}
    assert metrics["test"]["mae"] < metrics["baseline_test_mae"]
    assert metrics["improvement_vs_baseline_pct"]["test"] > 20
    assert metrics["improvement_vs_baseline_pct"]["cv"] > 20
    assert 0 <= metrics["test"]["coverage_p10_p90"] <= 1
    assert metrics["breakdown"]["ds_code"] and metrics["breakdown"]["harvest_year"]
    card = json.loads((d / "model_card.json").read_text())
    assert card["dataset_version"] == "cd-synth0000a" and card["task"] == "exploitation"
    assert card["n_train"] == 160 and card["n_test"] == 40
    assert {"numeric", "categorical", "roles"} <= set(card["features"])
    assert "training_ranges" in card and "scikit-learn" in card["libraries"]
    assert "Cost model" in (d / "REPORT.md").read_text(encoding="utf-8")


def test_model_id_is_deterministic(trained, tmp_path):
    cfg, res = trained
    cfg2 = make_cfg(tmp_path)
    write_dataset(cfg2.datasets_dir, "cd-synth0000a", make_rows(200, 10))
    assert train("exploitation", cfg2, "cd-synth0000a").model_id == res.model_id
    write_dataset(cfg2.datasets_dir, "cd-synth0000b", make_rows(200, 10))
    assert train("exploitation", cfg2, "cd-synth0000b").model_id != res.model_id


def test_test_split_never_used_for_selection(trained, tmp_path):
    """Scrambling the held-out targets must not change CV results or the chosen candidate."""
    cfg, res = trained
    cfg2 = make_cfg(tmp_path)
    df = make_rows(200, 10)
    df.loc[df["split"] == "test", ["target", "target_nominal"]] *= 7.0
    write_dataset(cfg2.datasets_dir, "cd-synth0000a", df)
    res2 = train("exploitation", cfg2, "cd-synth0000a")
    m1 = json.loads((res.model_dir / "metrics.json").read_text())
    m2 = json.loads((res2.model_dir / "metrics.json").read_text())
    assert res2.selected == res.selected
    assert m1["cv"] == m2["cv"]
    assert m1["test"]["mae"] != m2["test"]["mae"]
    cv_ids = set(pd.read_parquet(res.model_dir / "predictions_cv.parquet")["obs_id"])
    test_ids = set(pd.read_parquet(res.model_dir / "predictions_test.parquet")["obs_id"])
    assert cv_ids and test_ids and not cv_ids & test_ids
    cv = pd.read_parquet(res.model_dir / "predictions_cv.parquet")
    assert set(cv["fold"].dropna().astype(int)) == {0, 1, 2, 3, 4}


def test_min_rows_guard(tmp_path):
    cfg = make_cfg(tmp_path)
    write_dataset(cfg.datasets_dir, "cd-tiny", make_rows(20, 2, test_districts=1))
    with pytest.raises(InsufficientDataError, match="insufficient data"):
        train("exploitation", cfg, "cd-tiny")
    assert not cfg.models_dir.exists()
    # many rows but too few districts
    write_dataset(cfg.datasets_dir, "cd-fewgroups", make_rows(100, 2, test_districts=1))
    with pytest.raises(InsufficientDataError, match="group_os"):
        train("exploitation", cfg, "cd-fewgroups")
    # no rows at all (the transport table of a young dataset)
    with pytest.raises(InsufficientDataError):
        train("transport", cfg, "cd-tiny")


def test_force_writes_flagged_model(tmp_path):
    cfg = make_cfg(tmp_path)
    write_dataset(cfg.datasets_dir, "cd-tiny", make_rows(20, 4, test_districts=1))
    res = train("exploitation", cfg, "cd-tiny", force=True)
    assert res.insufficient_data
    assert "INSUFFICIENT DATA" in (res.model_dir / "REPORT.md").read_text(encoding="utf-8")
    [m] = registry.list_models(cfg.models_dir)
    assert m["insufficient_data"] and not m["active"]
    with pytest.raises(registry.RegistryError, match="insufficient"):
        registry.activate(cfg.models_dir, res.model_id)
    registry.activate(cfg.models_dir, res.model_id, allow_insufficient=True)
    assert registry.active_id(cfg.models_dir, "exploitation") == res.model_id


# --- prediction mechanics ---------------------------------------------------------------------


def test_quantiles_ordered_coverage_and_ood(trained):
    cfg, res = trained
    model = CostModel.load(res.model_dir / "model.joblib")
    df, _ = load_training_table(cfg.datasets_dir / "cd-synth0000a", "exploitation")
    X = features.build_frame(df, model.fs)
    q = model.predict_quantiles(X)
    assert (q["p10"] <= q["p50"]).all() and (q["p50"] <= q["p90"]).all()
    assert (q > 0).all().all()
    m = evaluate.regression_metrics(df["target"], q["p10"], q["p50"], q["p90"])
    assert 0.3 < m["coverage_p10_p90"] <= 1.0 and m["mean_interval_width"] > 0
    # prediction follows the generating relation: steeper -> costlier
    base = features.build_frame([model.medians], model.fs)
    lo, hi = base.copy(), base.copy()
    lo["agg_slope_mean"], hi["agg_slope_mean"] = 6.0, 34.0
    assert model.predict_quantiles(hi)["p50"].iloc[0] > model.predict_quantiles(lo)["p50"].iloc[0]
    # drivers: signed, top 5, slope or distance dominates
    drv = model.drivers(hi)
    assert len(drv) <= 5 and {"feature", "label", "impact"} <= set(drv[0])
    assert drv[0]["feature"] in ("agg_slope_mean", "extraction_distance_m")
    assert [abs(d["impact"]) for d in drv] == sorted((abs(d["impact"]) for d in drv), reverse=True)
    # OOD
    assert model.out_of_range(base) == []
    far = base.copy()
    far["agg_slope_mean"] = 80.0
    far["ds_code"] = "unseen"
    assert set(model.out_of_range(far)) == {"agg_slope_mean", "ds_code"}
    # unknown category / all-NaN rows still predict
    nan_row = features.build_frame([{}], model.fs)
    assert np.isfinite(model.predict_quantiles(nan_row).to_numpy()).all()


def test_evaluate_on_other_dataset(trained, tmp_path):
    cfg, res = trained
    cfg2 = CostModelConfig(models_dir=cfg.models_dir, datasets_dir=tmp_path / "ds")
    write_dataset(cfg2.datasets_dir, "cd-synth0000c", make_rows(120, 10, seed=5))
    out = evaluate.evaluate_model(res.model_dir, cfg2, "cd-synth0000c", "all")
    assert out["scores"]["n"] == 120 and out["improvement_vs_baseline_pct"] > 0
    assert (res.model_dir / "evaluations" / "cd-synth0000c" / "REPORT.md").is_file()


# --- inference on a synthetic DEM -------------------------------------------------------------

POLYGON = {
    "type": "Polygon",
    "coordinates": [
        [[24.10, 47.60], [24.12, 47.60], [24.12, 47.62], [24.10, 47.62], [24.10, 47.60]]
    ],
}


@pytest.fixture(scope="module")
def cd_cfg(tmp_path_factory):
    root = tmp_path_factory.mktemp("cdcfg")
    n = 400
    xx = np.tile(np.arange(n, dtype=np.float32), (n, 1))
    with rasterio.open(
        root / "dem.tif",
        "w",
        driver="GTiff",
        width=n,
        height=n,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(23.9, 47.9, 0.0015, 0.0015),
        nodata=-9999,
    ) as d:
        d.write(500 + xx * 0.0015 * 75_000 * 0.2, 1)
    toml = (BACKEND / "costdata.toml").read_text(encoding="utf-8")
    toml = (
        toml.replace('root = "../data/costdata"', 'root = "out"')
        .replace('models_dir = "../data/costmodel/models"', 'models_dir = "models"')
        .replace('source = "glo30"', 'source = "file"')
        .replace('file = ""', 'file = "dem.tif"')
    )
    p = root / "costdata.toml"
    p.write_text(toml, encoding="utf-8")
    return p


def test_inference_terrain_matches_training_columns(cd_cfg):
    cfg, cd = cmconfig.load(cd_cfg)
    geom = inference.parse_geometry(POLYGON)
    terrain = inference.terrain_for(geom, cd, cfg)
    assert (
        set(terrain["features"]) == set(AGG) == {f"agg_{c}" for c in TERRAIN_COLS} | {"agg_area_ha"}
    )
    # identical to calling the costdata code path directly
    dem = DemSource(cd.dem, cd.paths.raw)
    g = shape(transform_geom("EPSG:4326", dem.crs, POLYGON))
    x0, y0, x1, y1 = g.bounds
    h = float(cd.dem["halo_m"])
    z, tr, _ = dem.window((x0 - h, y0 - h, x1 + h, y1 + h))
    direct = terrain_features(z, tr, dem.res, g, cd.terrain)
    assert terrain["features"]["agg_slope_mean"] == pytest.approx(direct["slope_mean"])
    assert 8 < terrain["features"]["agg_slope_mean"] < 16
    assert terrain["area_ha"] == pytest.approx(g.area / 1e4)
    assert inference.terrain_for(geom, cd, cfg) is terrain  # LRU cache hit


def test_inference_rejects_bad_geometry(cd_cfg):
    cfg, cd = cmconfig.load(cd_cfg)
    with pytest.raises(inference.InferenceError):
        inference.parse_geometry({"type": "Point", "coordinates": [24, 47]})
    with pytest.raises(inference.InferenceError, match="Romania"):
        inference.parse_geometry(
            {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}
        )
    with pytest.raises(inference.InferenceError):
        inference.parse_geometry({"type": "Polygon", "coordinates": []})
    big = inference.parse_geometry(
        {
            "type": "Polygon",
            "coordinates": [[[23.95, 47.35], [24.4, 47.35], [24.4, 47.85], [23.95, 47.35]]],
        }
    )
    with pytest.raises(inference.InferenceError, match="exceeds"):
        inference.terrain_for(big, cd, cfg)
    outside = inference.parse_geometry(  # romania, but outside the synthetic DEM -> NoData
        {"type": "Polygon", "coordinates": [[[26, 45], [26.01, 45], [26.01, 45.01], [26, 45]]]}
    )
    with pytest.raises(inference.InferenceError, match="insufficient"):
        inference.terrain_for(outside, cd, cfg)


# --- API --------------------------------------------------------------------------------------


@pytest.fixture
def api(cd_cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("FORESTGUARD_COSTDATA_CONFIG", str(cd_cfg))
    monkeypatch.setenv("FORESTGUARD_COSTMODEL_DIR", str(tmp_path / "models"))
    return TestClient(app)


def _install(trained, tmp_path) -> str:
    _, res = trained
    dst = tmp_path / "models" / res.model_id
    shutil.copytree(res.model_dir, dst)
    return res.model_id


def test_api_no_models_is_empty_and_503(api):
    assert api.get("/api/costmodel/models").json() == []
    r = api.post("/api/costmodel/predict", json={"geometry": POLYGON})
    assert r.status_code == 503 and "no active" in r.json()["detail"]
    assert api.post("/api/costmodel/predict/batch", json={"features": []}).status_code == 503
    assert api.get("/api/costmodel/models/cm-exploitation-000000000000").status_code == 404
    assert api.get("/api/costmodel/models/..%2F..%2Fx").status_code == 404


def test_api_models_and_predict(api, trained, tmp_path):
    mid = _install(trained, tmp_path)
    [m] = api.get("/api/costmodel/models").json()
    assert m["model_id"] == mid and m["task"] == "exploitation" and not m["active"]
    assert m["mae"] is not None and m["metrics_source"] == "test"
    detail = api.get(f"/api/costmodel/models/{mid}").json()
    assert detail["card"]["model_id"] == mid and "feature_importance" in detail["metrics"]
    png = api.get(f"/api/costmodel/models/{mid}/plots/predicted_vs_actual_test.png")
    assert png.status_code == 200 and png.content[:4] == b"\x89PNG"
    assert api.get(f"/api/costmodel/models/{mid}/plots/nope.png").status_code == 404
    assert api.get(f"/api/costmodel/models/{mid}/plots/..%2Fmodel.joblib").status_code == 404

    # still no active model -> 503
    assert api.post("/api/costmodel/predict", json={"geometry": POLYGON}).status_code == 503
    registry.activate(tmp_path / "models", mid)
    assert api.get("/api/costmodel/models").json()[0]["active"] is True

    body = {
        "geometry": POLYGON,
        "tasks": ["exploitation"],
        "stand": {"extraction_distance_m": 900, "ds_code": "D1", "volume_net_m3": 1500},
    }
    r = api.post("/api/costmodel/predict", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    p = out["predictions"]["exploitation"]
    assert p["model_id"] == mid and p["unit"] == "RON/m3"
    assert 0 < p["p10"] <= p["p50"] <= p["p90"]
    assert p["drivers"] and isinstance(p["flags"], list)
    assert out["terrain"]["agg_slope_mean"] > 0 and out["area_ha"] > 100
    # transport has no active model -> 503 when asked (default asks for both)
    assert api.post("/api/costmodel/predict", json={"geometry": POLYGON}).status_code == 503

    # invalid geometry -> 422
    for bad in (
        {"type": "Point", "coordinates": [24.1, 47.6]},
        {"type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]},
    ):
        r = api.post("/api/costmodel/predict", json={"geometry": bad, "tasks": ["exploitation"]})
        assert r.status_code == 422, bad

    batch = {
        "type": "FeatureCollection",
        "tasks": ["exploitation"],
        "features": [
            {"type": "Feature", "id": "a", "geometry": POLYGON, "properties": {}},
            {"type": "Feature", "id": "b", "geometry": {"type": "Point", "coordinates": [24, 47]}},
        ],
    }
    r = api.post("/api/costmodel/predict/batch", json=batch)
    assert r.status_code == 200
    a, b = r.json()["items"]
    assert a["id"] == "a" and a["prediction"]["predictions"]["exploitation"]["p50"] > 0
    assert b["prediction"] is None and "Polygon" in b["error"]


def test_api_batch_limit(api, trained, tmp_path):
    mid = _install(trained, tmp_path)
    registry.activate(tmp_path / "models", mid)
    feats = [{"type": "Feature", "geometry": POLYGON}] * 201
    r = api.post(
        "/api/costmodel/predict/batch", json={"features": feats, "tasks": ["exploitation"]}
    )
    assert r.status_code == 422


# --- CLI + isolation --------------------------------------------------------------------------


def test_cli_train_list_activate_predict(cd_cfg, tmp_path, monkeypatch):
    cfg, cd = cmconfig.load(cd_cfg)
    monkeypatch.setenv("FORESTGUARD_COSTMODEL_DIR", str(tmp_path / "models"))
    write_dataset(cd.paths.datasets, "cd-synth0000a", make_rows(200, 10))
    runner = CliRunner()
    base = ["--config", str(cd_cfg)]
    r = runner.invoke(cm_app, ["train", "--task", "exploitation", *base])
    assert r.exit_code == 0, r.output
    assert "trained cm-exploitation-" in r.output
    r = runner.invoke(cm_app, ["train", "--task", "transport", *base])
    assert r.exit_code == 0 and "insufficient data" in r.output
    r = runner.invoke(cm_app, ["list", *base])
    assert "cm-exploitation-" in r.output and "*" not in r.output.split("cm-")[0]
    mid = r.output.split()[0] if not r.output.startswith("*") else r.output.split()[1]
    r = runner.invoke(cm_app, ["activate", mid, *base])
    assert r.exit_code == 0 and f"active exploitation model: {mid}" in r.output
    gj = tmp_path / "area.geojson"
    gj.write_text(json.dumps({"type": "Feature", "geometry": POLYGON, "properties": {}}))
    r = runner.invoke(
        cm_app,
        ["predict", "--geojson", str(gj), "--task", "exploitation", "--ds-code", "D1", *base],
    )
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["exploitation"]["p10"] > 0
    r = runner.invoke(cm_app, ["activate", "cm-exploitation-000000000000", *base])
    assert r.exit_code == 1


def test_default_models_dir_is_not_under_tests(monkeypatch):
    monkeypatch.delenv("FORESTGUARD_COSTMODEL_DIR", raising=False)
    cfg, _ = cmconfig.load()
    assert cfg.models_dir.as_posix().endswith("data/costmodel/models")
    assert cdconfig.load().paths.datasets.name == "60_datasets"

"""GET /geo/comune and POST /costmodel/scan (docs/COMUNA_PROFIT_SCAN_PLAN.md). Fully offline."""

from __future__ import annotations

import shutil

import httpx
import pytest
from fastapi.testclient import TestClient
from test_costmodel import POLYGON, cd_cfg, make_cfg, make_rows, make_schema, write_dataset  # noqa: F401

from forestguard.api.main import app
from forestguard.api.routes import geo
from forestguard.costmodel import inference, registry
from forestguard.costmodel.train import train

# --- /geo/comune ------------------------------------------------------------------------------

NOMINATIM = [
    {  # the commune itself
        "name": "Moisei",
        "lat": "47.6561",
        "lon": "24.5483",
        "category": "boundary",
        "type": "administrative",
        "admin_level": "8",
        "addresstype": "municipality",
        "boundingbox": ["47.5", "47.8", "24.4", "24.7"],  # south, north, west, east
        "address": {"municipality": "Moisei", "county": "Maramureș", "country": "România"},
    },
    {  # a village with the same name nearby (kept: different label is not required, lon differs)
        "name": "Moisei",
        "lat": "47.30",
        "lon": "24.10",
        "category": "place",
        "type": "village",
        "addresstype": "village",
        "address": {"village": "Moisei", "county": "Bistrița-Năsăud"},
    },
    {  # not administrative: a road
        "name": "Strada Moisei",
        "lat": "47.0",
        "lon": "24.0",
        "category": "highway",
        "type": "residential",
        "address": {"county": "Cluj"},
    },
    {  # administrative boundary above commune level (county): dropped
        "name": "Moisei County",
        "lat": "47.0",
        "lon": "24.0",
        "category": "boundary",
        "type": "administrative",
        "admin_level": "6",
        "addresstype": "county",
    },
]


@pytest.fixture
def geo_api(monkeypatch):
    geo._cache.clear()
    calls: list[tuple[str, int]] = []

    def fake(q, limit):
        calls.append((q, limit))
        return NOMINATIM

    monkeypatch.setattr(geo, "_fetch", fake)
    return TestClient(app), calls


def test_geo_short_query_is_empty_without_upstream(geo_api):
    c, calls = geo_api
    assert c.get("/api/geo/comune?q=M").json() == []
    assert c.get("/api/geo/comune").json() == []
    assert calls == []


def test_geo_filters_and_shapes_results(geo_api):
    c, _ = geo_api
    r = c.get("/api/geo/comune?q=Moisei")
    assert r.status_code == 200
    hits = r.json()
    assert [h["label"] for h in hits] == ["Moisei, Maramureș", "Moisei, Bistrița-Năsăud"]
    first = hits[0]
    assert first == {
        "name": "Moisei",
        "county": "Maramureș",
        "label": "Moisei, Maramureș",
        "lon": 24.5483,
        "lat": 47.6561,
        "bbox": [24.4, 47.5, 24.7, 47.8],  # [w, s, e, n]
    }
    assert hits[1]["bbox"] is None
    assert len(c.get("/api/geo/comune?q=Moisei&limit=1").json()) == 1


def test_geo_caches_answers(geo_api):
    c, calls = geo_api
    c.get("/api/geo/comune?q=Moisei")
    c.get("/api/geo/comune?q=moisei ")  # same key after strip/casefold
    assert len(calls) == 1


def test_geo_upstream_failure_is_502(monkeypatch):
    geo._cache.clear()

    def boom(q, limit):
        raise httpx.ConnectTimeout("slow")

    monkeypatch.setattr(geo, "_fetch", boom)
    assert TestClient(app).get("/api/geo/comune?q=Moisei").status_code == 502


def test_geo_upstream_request_shape(monkeypatch):
    """The real _fetch: generic UA, Romania only, 8 s timeout, throttled."""
    seen = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return []

    def fake_get(url, params, headers, timeout):
        seen.update(url=url, params=params, headers=headers, timeout=timeout)
        return Resp()

    monkeypatch.setattr(geo.httpx, "get", fake_get)
    monkeypatch.setattr(geo, "MIN_INTERVAL_S", 0.0)
    geo._fetch("Moisei", 8)
    assert seen["headers"] == {"User-Agent": "ForestGuard/0.1"}
    assert seen["params"]["countrycodes"] == "ro" and seen["params"]["format"] == "jsonv2"
    assert seen["params"]["addressdetails"] == 1 and seen["timeout"] == 8.0


def test_geo_throttle_spaces_upstream_calls(monkeypatch):
    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return []

    monkeypatch.setattr(geo.httpx, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(geo, "MIN_INTERVAL_S", 0.3)
    sleeps = []
    monkeypatch.setattr(geo.time, "sleep", lambda s: sleeps.append(s))
    geo._fetch("a", 1)
    geo._fetch("b", 1)
    assert sleeps and 0 < sleeps[-1] <= 0.3 + 1e-6


# --- /costmodel/scan --------------------------------------------------------------------------


def _schema() -> list[dict]:
    return [*make_schema(), {"name": "haul_km", "type": "double", "role": "F"}]


@pytest.fixture(scope="module")
def scan_models(tmp_path_factory):
    root = tmp_path_factory.mktemp("scan")
    cfg = make_cfg(root)
    df = make_rows(200, 10)
    ds = write_dataset(cfg.datasets_dir, "cd-synth0000s", df, _schema())
    tr = df.copy()
    tr["haul_km"] = tr["extraction_distance_m"] / 40.0  # 5..50 km
    tr["target"] = 8 + 0.55 * tr["haul_km"]
    tr.drop(columns=["target_exploitation"]).to_parquet(ds / "train_transport.parquet")
    ex = train("exploitation", cfg, "cd-synth0000s")
    tp = train("transport", cfg, "cd-synth0000s")
    return cfg, ex, tp


@pytest.fixture
def scan_api(cd_cfg, tmp_path, monkeypatch, scan_models):  # noqa: F811
    monkeypatch.setenv("FORESTGUARD_COSTDATA_CONFIG", str(cd_cfg))
    monkeypatch.setenv("FORESTGUARD_COSTMODEL_DIR", str(tmp_path / "models"))

    def install(*results):
        for res in results:
            shutil.copytree(res.model_dir, tmp_path / "models" / res.model_id)
            registry.activate(tmp_path / "models", res.model_id)

    return TestClient(app), install


def _cell(cid="c1", **props):
    return {"id": cid, "geometry": POLYGON, "properties": props}


def test_scan_without_exploitation_model_is_503(scan_api):
    c, _ = scan_api
    r = c.post("/api/costmodel/scan", json={"features": [_cell()]})
    assert r.status_code == 503


def test_scan_contract_and_profit_math(scan_api, scan_models):
    c, install = scan_api
    _, ex, tp = scan_models
    install(ex, tp)
    body = {
        "features": [_cell("c_12_7", forest_fraction=0.5, skid_m=640, haul_km=23.5)],
        "stand": {"harvest_year": 2026},
    }
    r = c.post("/api/costmodel/scan", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["model_ids"] == {"exploitation": ex.model_id, "transport": tp.model_id}
    a = out["assumptions"]
    assert a == {"timber_price_ron_m3": 330, "standing_volume_m3_ha": 280, "harvest_share": 0.25}
    [it] = out["items"]
    assert it["id"] == "c_12_7" and it["error"] is None
    e, t, p = it["exploit"], it["transport"], it["profit_ron_m3"]
    assert 0 < e["p10"] <= e["p50"] <= e["p90"] and 0 < t["p10"] <= t["p50"] <= t["p90"]
    assert p["p50"] == pytest.approx(330 - e["p50"] - t["p50"])
    assert p["p10"] == pytest.approx(330 - e["p90"] - t["p90"])
    assert p["p90"] == pytest.approx(330 - e["p10"] - t["p10"])
    area_ha = c.post(
        "/api/costmodel/predict", json={"geometry": POLYGON, "tasks": ["exploitation"]}
    ).json()["area_ha"]
    assert it["volume_m3"] == pytest.approx(area_ha * 0.5 * 280 * 0.25)
    assert it["profit_total_ron"] == pytest.approx(p["p50"] * it["volume_m3"])
    assert it["drivers"] and {"feature", "label", "impact"} <= set(it["drivers"][0])
    assert isinstance(it["flags"], list) and "no_transport_model" not in it["flags"]
    assert it["terrain"]["agg_slope_mean"] > 0


def test_scan_per_cell_properties_override_stand(scan_api, scan_models):
    c, install = scan_api
    _, ex, tp = scan_models
    install(ex, tp)
    body = {
        "features": [
            _cell("near", haul_km=5.0, skid_m=300),
            _cell("far", haul_km=45.0, skid_m=1800),
        ],
        "stand": {"extraction_distance_m": 999, "haul_km": 999},  # per-cell values win
    }
    near, far = c.post("/api/costmodel/scan", json=body).json()["items"]
    assert far["transport"]["p50"] > near["transport"]["p50"] + 5
    assert far["exploit"]["p50"] > near["exploit"]["p50"]
    assert far["profit_ron_m3"]["p50"] < near["profit_ron_m3"]["p50"]


def test_scan_without_transport_model(scan_api, scan_models):
    c, install = scan_api
    _, ex, _ = scan_models
    install(ex)
    r = c.post("/api/costmodel/scan", json={"features": [_cell()]})
    assert r.status_code == 200
    out = r.json()
    assert out["model_ids"]["transport"] is None
    [it] = out["items"]
    assert it["transport"] is None and "no_transport_model" in it["flags"]
    assert it["profit_ron_m3"]["p50"] == pytest.approx(330 - it["exploit"]["p50"])
    assert it["volume_m3"] > 0  # forest_fraction defaults to 1


def test_scan_cell_error_does_not_fail_request(scan_api, scan_models):
    c, install = scan_api
    _, ex, tp = scan_models
    install(ex, tp)
    bad = {"id": "bad", "geometry": {"type": "Point", "coordinates": [24, 47]}}
    out = c.post("/api/costmodel/scan", json={"features": [_cell("ok"), bad]}).json()
    ok, b = out["items"]
    assert ok["error"] is None and ok["profit_ron_m3"]
    assert b["id"] == "bad" and "Polygon" in b["error"] and b["profit_ron_m3"] is None


def test_scan_limit_and_dem_outage(scan_api, scan_models, monkeypatch):
    c, install = scan_api
    _, ex, tp = scan_models
    install(ex, tp)
    r = c.post("/api/costmodel/scan", json={"features": [_cell(str(i)) for i in range(201)]})
    assert r.status_code == 422

    def down(*a, **k):
        raise inference.DemUnavailable("no tiles")

    monkeypatch.setattr(inference, "terrain_for", down)
    assert c.post("/api/costmodel/scan", json={"features": [_cell()]}).status_code == 502


def test_scan_reads_profit_assumptions_from_toml(scan_api, scan_models, cd_cfg):  # noqa: F811
    c, install = scan_api
    _, ex, tp = scan_models
    install(ex, tp)
    original = cd_cfg.read_text(encoding="utf-8")
    try:
        text = original.replace("timber_price_ron_m3 = 330", "timber_price_ron_m3 = 400")
        text = text.replace("harvest_share = 0.25", "harvest_share = 0.5")
        assert text != original
        cd_cfg.write_text(text, encoding="utf-8")
        a = c.post("/api/costmodel/scan", json={"features": [_cell()]}).json()["assumptions"]
    finally:
        cd_cfg.write_text(original, encoding="utf-8")
    assert a == {"timber_price_ron_m3": 400, "standing_volume_m3_ha": 280, "harvest_share": 0.5}

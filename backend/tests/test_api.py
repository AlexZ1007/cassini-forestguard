import time

import pytest
from fastapi.testclient import TestClient

from forestguard.api.main import app

client = TestClient(app)


def test_health():
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_dashboard():
    r = client.get("/api/dashboard")
    assert r.status_code == 200
    body = r.json()
    assert set(body["kpis"]) == {"illegal_ha", "open_cases", "vehicles_involved",
                                 "border_crossings"}
    assert body["kpis"]["open_cases"] == len(body["cases"]) >= 2
    severities = [c["severity"] for c in body["cases"]]
    assert severities == sorted(severities, reverse=True)


def test_cases_list_and_filter():
    r = client.get("/api/cases")
    assert r.status_code == 200
    assert len(r.json()) >= 2
    r = client.get("/api/cases", params={"classification": "partial"})
    assert [c["classification"] for c in r.json()] == ["partial"]


def test_case_detail():
    r = client.get("/api/cases/case-001")
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == "case-001"
    assert body["zone"]["geometry"]["type"] == "Polygon"
    assert body["score_breakdown"]["total"] == body["severity"]


def test_case_unknown_404():
    assert client.get("/api/cases/nope").status_code == 404
    assert client.get("/api/cases/nope/journey").status_code == 404


def test_journey():
    r = client.get("/api/cases/case-001/journey")
    assert r.status_code == 200
    body = r.json()
    assert len(body["legs"]) == 2
    assert body["border_events"] and body["handoffs"]


def test_loss_layer_in_maramures_wgs84():
    r = client.get("/api/layers/loss")
    assert r.status_code == 200
    fc = r.json()
    assert fc["type"] == "FeatureCollection" and fc["features"]
    for f in fc["features"]:
        for lon, lat in f["geometry"]["coordinates"][0]:
            assert 23.5 <= lon <= 24.5 and 47.6 <= lat <= 47.9


def test_vehicle_trace():
    r = client.get("/api/vehicles/TR-301/trace")
    assert r.status_code == 200
    body = r.json()
    assert body["tamper_flag"] is True and body["gaps"]
    assert len(body["route"]) >= 2


def test_vehicle_unknown_404():
    assert client.get("/api/vehicles/nope/trace").status_code == 404


def test_runs_lifecycle():
    r = client.post(
        "/api/runs", json={"aoi": "maramures", "before": "2026-07-04", "after": "2026-08-18"}
    )
    assert r.status_code == 201
    run = r.json()
    assert [s["stage"] for s in run["stages"]] == [1, 2, 3, 4, 5]
    got = client.get(f"/api/runs/{run['id']}")
    assert got.status_code == 200 and got.json()["id"] == run["id"]
    assert run["id"] in [x["id"] for x in client.get("/api/runs").json()]


def test_run_unknown_404():
    assert client.get("/api/runs/nope").status_code == 404


def test_run_progress_reaches_done(monkeypatch):
    from forestguard.api.routes import runs

    monkeypatch.setattr(runs, "STAGE_SECONDS", 0.01)
    run = client.post("/api/runs", json={"aoi": "a", "before": "x", "after": "y"}).json()
    time.sleep(0.1)
    assert client.get(f"/api/runs/{run['id']}").json()["status"] == "done"


@pytest.mark.parametrize(
    "origin,allowed", [("http://localhost:5173", True), ("http://evil.example", False)]
)
def test_cors(origin, allowed):
    r = client.get("/api/health", headers={"Origin": origin})
    assert ("access-control-allow-origin" in r.headers) is allowed


def test_config_loads():
    from forestguard.config import load_settings

    s = load_settings()
    assert s.stage1.TCD_MIN == 30 and s.stage2.PERMIT_RADIUS_M == 100
    assert s.stage3.VEHICLE_MARGIN_M == 2000 and s.stage5.MAX_HOPS == 4

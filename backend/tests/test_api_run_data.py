"""API on a real (simulated) pipeline run [B3-B6]: POST /api/runs, then read its results."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from forestguard.api.main import app

client = TestClient(app)


@pytest.fixture(scope="module")
def run_id(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv("FORESTGUARD_DATA_DIR", str(tmp_path_factory.mktemp("data")))
    mp.delenv("FORESTGUARD_RUN_DIR", raising=False)
    body = {"aoi": "simulated", "before": "2025-06-01", "after": "2025-06-15"}
    r = client.post("/api/runs", json=body)
    assert r.status_code == 201
    run = client.get(f"/api/runs/{r.json()['id']}").json()  # background task has run
    assert run["status"] == "done", run
    assert [s["status"] for s in run["stages"]] == ["done"] * 5
    yield run["id"]
    mp.undo()


def test_dashboard_from_run(run_id):
    body = client.get("/api/dashboard").json()
    assert body["run_id"] == run_id
    ids = [c["id"] for c in body["cases"]]
    assert ids == ["CASE-LA-001", "CASE-LA-003", "CASE-LA-002", "CASE-LA-005"]
    k = body["kpis"]
    assert k["open_cases"] == 4 and k["border_crossings"] == 1
    assert k["vehicles_involved"] == 4  # V-A1, V-A2, V-B1, V-C1
    assert client.get("/api/dashboard", params={"run": run_id}).json()["run_id"] == run_id
    assert client.get("/api/dashboard", params={"run": "nope"}).status_code == 404


def test_case_detail_from_run(run_id):
    c = client.get("/api/cases/CASE-LA-002").json()
    assert c["classification"] == "partial" and c["zone"]["geometry"]["type"] == "Polygon"
    assert c["score_breakdown"]["total"] == c["severity"]
    assert sum(v for k, v in c["score_breakdown"].items() if k != "total") == c["severity"]
    assert [p["permit_id"] for p in c["permits"]] == ["P-B1"]
    assert c["vehicle_list"][0]["toll_consistency"] is None  # V-B1 passed no gantry
    assert client.get("/api/cases", params={"classification": "partial"}).json()[0]["id"] == (
        "CASE-LA-002"
    )


def test_journey_from_run(run_id):
    j = client.get("/api/cases/CASE-LA-001/journey").json()
    assert [(leg["vehicle_id"], leg["to_node"]) for leg in j["legs"]] == [
        ("V-A1", "deposit:D-001"),
        ("V-A2", "border:C-01"),
    ]
    assert all(len(leg["path"]) >= 2 for leg in j["legs"])
    assert [(h["from_vehicle"], h["to_vehicle"]) for h in j["handoffs"]] == [("V-A1", "V-A2")]
    assert j["border_events"][0]["name"].startswith("Sighetu")
    empty = client.get("/api/cases/CASE-LA-005/journey").json()
    assert empty["legs"] == [] and empty["confidence"] == 0


def test_vehicle_trace_from_run(run_id):
    t = client.get("/api/vehicles/V-C1/trace").json()
    assert t["tamper_flag"] is True and len(t["gaps"]) == 1
    assert sorted(p["matched"] for p in t["toll_passages"]) == [False, True]
    assert t["toll_consistency"] == 0.5
    assert any(s["kind"] == "deposit" for s in t["stops"])
    assert client.get("/api/vehicles/V-A2/trace").json()["stops"][1]["kind"] == "border"
    assert client.get("/api/vehicles/nope/trace").status_code == 404


def test_loss_layer_from_run(run_id):
    fc = client.get("/api/layers/loss").json()
    by_id = {f["id"]: f["properties"] for f in fc["features"]}
    assert by_id["LA-004"]["classification"] == "legal" and by_id["LA-004"]["case_id"] is None
    assert by_id["LA-001"]["case_id"] == "CASE-LA-001"


def test_evidence_pack_from_run(run_id):
    import io
    import json
    import zipfile

    for case_id in ("CASE-LA-001", "CASE-LA-005"):
        r = client.get(f"/api/cases/{case_id}/evidence.zip")
        assert r.status_code == 200, r.text
        z = zipfile.ZipFile(io.BytesIO(r.content))
        assert json.loads(z.read(f"forestguard-case-{case_id}/manifest.json"))["run_id"] == run_id
        assert json.loads(z.read(f"forestguard-case-{case_id}/case.json"))["id"] == case_id

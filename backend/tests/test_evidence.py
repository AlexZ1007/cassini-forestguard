import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from forestguard.api import fixtures
from forestguard.api.main import app
from forestguard.api.schemas import CaseDetail
from forestguard.evidence.pack import CaseNotFound, build_evidence_pack
from forestguard.evidence.sources import FixtureSource

client = TestClient(app)
NOW = datetime(2026, 8, 20, 12, 0, tzinfo=UTC)
CASE_IDS = [c.id for c in fixtures.case_summaries()]
REQUIRED = ["report.pdf", "manifest.json", "case.json", "score_breakdown.json", "zone.geojson",
            "permits.geojson", "journey.geojson", "map.png"]


def _open(data: bytes) -> tuple[zipfile.ZipFile, str]:
    zf = zipfile.ZipFile(io.BytesIO(data))
    root = zf.namelist()[0].split("/")[0] + "/"
    return zf, root


def _check_fc(fc: dict) -> None:
    assert fc["type"] == "FeatureCollection"

    def walk(c):
        if isinstance(c[0], int | float):
            assert -180 <= c[0] <= 180 and -90 <= c[1] <= 90
        else:
            for x in c:
                walk(x)

    for f in fc["features"]:
        assert f["type"] == "Feature"
        walk(f["geometry"]["coordinates"])


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_pack_contents_and_hashes(case_id):
    zf, root = _open(build_evidence_pack(case_id, now=NOW))
    names = {n.removeprefix(root) for n in zf.namelist()}
    assert root == f"forestguard-case-{case_id}/"
    for r in REQUIRED:
        assert r in names
    case = CaseDetail.model_validate_json(zf.read(root + "case.json"))
    assert case.id == case_id
    for v in case.vehicle_list:
        for f in ("tachograph", "toll_passages", "gaps", "stops"):
            assert f"vehicles/{v.vehicle_id}/{f}.csv" in names
    manifest = json.loads(zf.read(root + "manifest.json"))
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    assert set(listed) == names - {"manifest.json"}
    for path, digest in listed.items():
        assert hashlib.sha256(zf.read(root + path)).hexdigest() == digest
    assert manifest["case_id"] == case_id
    for g in ("zone", "permits", "journey"):
        _check_fc(json.loads(zf.read(f"{root}{g}.geojson")))


def test_permit_circles():
    zf, root = _open(build_evidence_pack("case-002", now=NOW))
    fc = json.loads(zf.read(root + "permits.geojson"))
    kinds = {f["properties"]["kind"] for f in fc["features"]}
    assert kinds == {"permit", "permit_circle"}
    circle = next(f for f in fc["features"] if f["properties"]["kind"] == "permit_circle")
    assert circle["properties"]["radius_m"] == 100
    ring = circle["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1]


@pytest.mark.parametrize("case_id", CASE_IDS)
def test_pdf(case_id):
    zf, root = _open(build_evidence_pack(case_id, now=NOW))
    pdf = zf.read(root + "report.pdf")
    assert pdf.startswith(b"%PDF")
    reader = PdfReader(io.BytesIO(pdf))
    assert len(reader.pages) > 1
    text = "\n".join(p.extract_text() for p in reader.pages)
    case = fixtures.get_case(case_id)
    assert case_id in text
    assert str(case.severity) in text
    assert "Synthetic vehicle data" in text


def test_missing_imagery_is_reported_not_error():
    zf, root = _open(build_evidence_pack("case-001", now=NOW))
    manifest = json.loads(zf.read(root + "manifest.json"))
    assert any(m["item"] == "imagery" for m in manifest["missing"])
    assert not any(n.startswith(root + "imagery/") for n in zf.namelist())


def test_deterministic():
    def digest(data: bytes) -> dict[str, str]:
        zf, root = _open(data)
        return {n: hashlib.sha256(zf.read(n)).hexdigest() for n in zf.namelist()
                if not n.endswith("manifest.json")}

    a = digest(build_evidence_pack("case-001", now=NOW))
    b = digest(build_evidence_pack("case-001", now=NOW))
    assert a == b


def test_diacritics_do_not_crash():
    class Src(FixtureSource):
        def case(self, case_id):
            c = super().case(case_id)
            return c.model_copy(update={"title": "Tăiere ilegală în Șintereag – Țibleș → Baia"})

    zf, root = _open(build_evidence_pack("case-001", Src(), now=NOW))
    reader = PdfReader(io.BytesIO(zf.read(root + "report.pdf")))
    text = "\n".join(p.extract_text() for p in reader.pages)
    assert "Sintereag" in text
    case = json.loads(zf.read(root + "case.json"))
    assert "Șintereag" in case["title"]  # JSON keeps the original characters


def test_unknown_case():
    with pytest.raises(CaseNotFound):
        build_evidence_pack("nope")


def test_api():
    r = client.get("/api/cases/case-001/evidence.zip")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    cd = r.headers["content-disposition"]
    assert cd.startswith("attachment") and "forestguard-case-case-001-" in cd
    assert zipfile.is_zipfile(io.BytesIO(r.content))
    assert client.get("/api/cases/nope/evidence.zip").status_code == 404

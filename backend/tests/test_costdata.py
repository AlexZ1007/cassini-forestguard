"""Cost dataset pipeline tests (docs/COST_DATASET_SPEC.md section 12). Offline: no network."""

from __future__ import annotations

import json
import math
import shutil
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest
import rasterio
from rasterio.transform import from_origin
from shapely.geometry import box

from forestguard.costdata import config as cdconfig
from forestguard.costdata.dem import DemInvalid, check_elevation_file, glo30_tile_name
from forestguard.costdata.normalize import (
    codes_match,
    name_key,
    parse_number,
    parse_range_m,
    parse_up,
    ua_key,
    ua_parent,
    year_from_sumal,
)
from forestguard.costdata.stages import build, ingest, observations, parcels, terrain

FIXTURES = Path(__file__).parent / "fixtures" / "costdata"
BACKEND = Path(__file__).resolve().parents[1]


# --- normalizers ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "value", "flag"),
    [
        ("5193.40", 5193.40, None),
        ("1.234,56", 1234.56, None),
        ("12,5", 12.5, None),
        ("29B6.20", 2986.20, "ocr_repaired"),
        ("165g.96", 1659.96, "ocr_repaired"),
        ("1725.3S", 1725.35, "ocr_repaired"),
        ("56.33.58", 5633.58, "separator_inferred"),
        ("70.00%", 70.0, "percent"),
        ("100.000/0", 100.0, "percent"),
        ("łoomvo", None, "parse_error"),
        ("Doborit", None, "parse_error"),
        ("", None, None),
    ],
)
def test_parse_number(raw, value, flag):
    v, flags = parse_number(raw)
    assert v == (pytest.approx(value) if value is not None else None)
    if flag:
        assert flag in flags


def test_codes_and_keys():
    assert name_key("Ocolul Silvic Târgu Lăpuş") == "targu lapus"
    assert name_key("Baia_Sprie") == name_key("Baia Sprie") == "baia sprie"
    assert parse_up("IV")[0] == 4 and parse_up("10")[0] == 10 and parse_up("1.0")[0] == 1
    assert parse_up("U.P. IV Valea Rea")[0] == 4
    assert ua_key("12 a") == "12A" and ua_key("45 b1") == "45B1" and ua_key("184") == "184"
    assert ua_parent("45B1") == "45B" and ua_parent("45B") == "45" and ua_parent("45") is None
    assert codes_match("24001440024", "2400144002420")  # OCR glued "20" onto the deviz code
    assert not codes_match("24001440024", "24001440099")
    assert year_from_sumal("24001440024") == 2024
    assert parse_range_m("TAF 1751-2000m") == 1875.5


# --- terrain derivatives on synthetic DEMs [AC-09] ------------------------------------------------


def _plane(slope_deg: float, axis: str, n: int = 60, res: float = 30.0) -> np.ndarray:
    t = math.tan(math.radians(slope_deg))
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32) * res
    return (xx * t if axis == "east" else yy * t).astype(np.float32)  # rises east / south


@pytest.mark.parametrize(("slope", "axis", "aspect"), [(10, "east", 270), (25, "south", 0)])
def test_horn_plane(slope, axis, aspect):
    s, a, _ = terrain.horn(_plane(slope, axis), 30.0)
    inner = (slice(2, -2), slice(2, -2))
    assert np.nanmax(np.abs(s[inner] - slope)) < 0.1
    diff = (a[inner] - aspect + 180) % 360 - 180
    assert np.nanmax(np.abs(diff)) < 1.0


def test_zonal_features_plane_and_small_parcel():
    z = _plane(20, "east", n=100)
    tr = from_origin(0, 3000, 30, 30)
    f = terrain.terrain_features(z, tr, 30.0, box(1200, 1200, 1800, 1800), {})
    assert f["slope_mean"] == pytest.approx(20, abs=0.1)
    assert f["slope_pct_gt_10"] == 100 and f["slope_pct_gt_30"] == 0
    assert f["aspect_circ_mean_deg"] == pytest.approx(270, abs=1)
    assert f["nodata_fraction"] == 0 and f["terrain_flags"] == []
    tiny = terrain.terrain_features(z, tr, 30.0, box(1501, 1501, 1505, 1505), {})
    assert "ua_smaller_than_cell" in tiny["terrain_flags"]
    z_nan = z.copy()
    z_nan[:] = np.nan
    assert (
        "dem_no_coverage"
        in terrain.terrain_features(z_nan, tr, 30.0, box(1200, 1200, 1800, 1800), {})[
            "terrain_flags"
        ]
    )


def test_dem_guard_rejects_clipped_uint16(tmp_path):
    p = tmp_path / "clipped.tif"
    a = np.full((50, 50), 65535, np.uint16)
    with rasterio.open(
        p,
        "w",
        driver="GTiff",
        width=50,
        height=50,
        count=1,
        dtype="uint16",
        crs="EPSG:4326",
        transform=from_origin(24, 48, 0.01, 0.01),
    ) as d:
        d.write(a, 1)
    with pytest.raises(DemInvalid, match="clipped"):
        check_elevation_file(p)
    assert glo30_tile_name(47, 24) == "Copernicus_DSM_COG_10_N47_00_E024_00_DEM"


# --- pipeline on the sample CSVs (offline) --------------------------------------------------------


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    root = tmp_path_factory.mktemp("costdata")
    csv_dir = root / "csv"
    shutil.copytree(FIXTURES, csv_dir)
    (csv_dir / "manual").mkdir()
    (csv_dir / "manual" / "parcel_locations.csv").write_text(
        "lot_code,os,up,ua,lat,lon,radius_m,wkt,note\n24001440024,Poieni,10,D,47.70,24.20,250,,"
        "test\n",
        encoding="utf-8",
    )
    dem = root / "dem.tif"  # float DEM in metres: plane rising 0.01 m per m eastwards (approx.)
    n = 400
    lon0, lat0, step = 23.9, 47.9, 0.0015
    xx = np.tile(np.arange(n, dtype=np.float32), (n, 1))
    with rasterio.open(
        dem,
        "w",
        driver="GTiff",
        width=n,
        height=n,
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=from_origin(lon0, lat0, step, step),
        nodata=-9999,
    ) as d:
        d.write(500 + xx * step * 75_000 * 0.2, 1)
    toml = (BACKEND / "costdata.toml").read_text(encoding="utf-8")
    toml = (
        toml.replace('csv_dir = "../data/CSV"', 'csv_dir = "csv"')
        .replace('manual_dir = "../data/CSV/manual"', 'manual_dir = "csv/manual"')
        .replace('root = "../data/costdata"', 'root = "out"')
        .replace('source = "glo30"', 'source = "file"')
        .replace('file = ""', 'file = "dem.tif"')
    )
    p = root / "costdata.toml"
    p.write_text(toml, encoding="utf-8")
    return cdconfig.load(p)


def test_pipeline_end_to_end(cfg):
    counts = ingest.run(cfg)
    assert counts == {
        "documents": 2,
        "pages": 6,
        "lots": 1,
        "assortments": 35,
        "catalog": 0,
        "deviz_lines": 33,
    }
    assert ingest.run(cfg) == {}  # unchanged inputs -> skipped

    observations.run(cfg)
    [o] = pq.read_table(cfg.paths.interim / "economic_observation.parquet").to_pylist()
    assert o["ds_code"] == "MM" and o["os_key"] == "poieni" and o["harvest_year"] == 2024
    assert o["volume_net_m3"] == pytest.approx(1106, abs=0.5)  # 277361.40 / 250.78
    assert o["exploit_cost_ron_m3_nominal"] == pytest.approx(121854.35 / 1105.995, rel=1e-4)
    assert o["transport_cost_ron_m3_nominal"] is None
    assert o["extraction_distance_m"] is None  # OCR column shift: 1106 is a volume
    assert "extraction_distance_suspect" in o["qa_flags"]
    assert o["price_basis"] == "estimated_tariff"

    parcels.run(cfg, offline=True)  # empty cache -> district fetch fails, manual point wins
    links = pq.read_table(cfg.paths.interim / "obs_ua_link.parquet").to_pylist()
    assert [x["match_status"] for x in links] == ["manual"]
    geoms = pq.read_table(cfg.paths.interim / "obs_geometry.parquet")
    assert json.loads(geoms.schema.metadata[b"geo"])["columns"]["geometry"]["encoding"] == "WKB"

    assert terrain.run(cfg, offline=True)["computed"] == 1
    assert terrain.run(cfg, offline=True)["computed"] == 0  # cached by geom_hash
    [t] = pq.read_table(cfg.paths.features / "ua_terrain.parquet").to_pylist()
    assert t["dem_version"].startswith("file-") and t["nodata_fraction"] == 0
    assert 5 < t["slope_mean"] < 15  # ~0.15 m/m plane, distorted by lat/lon scaling

    res = build.run(cfg)
    assert res["eligible"] == {"exploitation": 1, "transport": 0}
    assert build.run(cfg)["skipped"] is True  # same inputs -> same version, untouched
    ds = Path(res["path"])
    tr = pq.read_table(ds / "train_exploitation.parquet")
    assert tr.num_rows == 1
    assert not set(tr.column_names) & build.X_COLUMNS  # VR-31
    assert not any(c.startswith("transport_cost") for c in tr.column_names)
    assert tr.column("target")[0].as_py() == pytest.approx(o["exploit_cost_ron_m3_nominal"])
    assert pq.read_table(ds / "train_transport.parquet").num_rows == 0
    report = json.loads((ds / "validation_report.json").read_text(encoding="utf-8"))
    assert report["exclusion_reasons"]["transport"] == {"no_target": 1}

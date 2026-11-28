"""Stage 1: loss detection between two synthetic snapshot rasters."""

import json

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from forestguard.pipeline import s1_loss
from forestguard.pipeline.runner import write_params
from forestguard.pipeline.zone_lookup import read_loss_areas


def _snapshot(path, ndvi, nbr):
    prof = dict(
        driver="GTiff", width=ndvi.shape[1], height=ndvi.shape[0], count=2, dtype="float32",
        crs="EPSG:3035", transform=from_origin(5_400_000, 2_700_000, 100, 100), nodata=-9999.0,
    )  # fmt: skip
    with rasterio.open(path, "w", **prof) as dst:
        dst.write(ndvi.astype("float32"), 1)
        dst.write(nbr.astype("float32"), 2)


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.delenv("FORESTGUARD_SNAPSHOT_DIR", raising=False)
    snap = tmp_path / "snapshots"
    snap.mkdir()
    ndvi = np.full((40, 40), 0.85)
    nbr = np.full((40, 40), 0.55)
    ndvi[:, :3] = -9999.0  # no real data in either month
    _snapshot(snap / "sentinel2_forest_2026_05_MAI.tif", ndvi, nbr)
    a_ndvi, a_nbr = ndvi.copy(), nbr.copy()
    a_ndvi[10:13, 10:14] = a_nbr[10:13, 10:14] = 0.2  # 12-cell cut -> one zone
    a_ndvi[30, 30] = a_nbr[30, 30] = 0.2  # single pixel -> noise, dropped
    a_ndvi[20:25, 0:3] = 0.1  # inside the no-data strip -> ignored
    _snapshot(snap / "sentinel2_forest_2026_07_IULIE.tif", a_ndvi, a_nbr)
    return tmp_path


def test_detects_one_zone_and_caches(data_dir):
    path, stats = s1_loss.cached_loss(data_dir, "2026_05_MAI", "2026_07_IULIE")
    zones = read_loss_areas(path)
    assert stats["zones"] == 1 and len(zones) == 1
    z = zones[0]
    assert z.area_ha == 12.0 and z.loss_id == "S2-202607-0001"
    assert z.geom.geom_type == "Polygon" and z.geom.is_valid
    assert 0 < z.geom.centroid.x < 60 and 30 < z.geom.centroid.y < 80  # reprojected to WGS84
    assert z.t_before.month == 5 and z.t_after.month == 7 and z.mean_delta < -0.6
    again, _ = s1_loss.cached_loss(data_dir, "2026_05_MAI", "2026_07_IULIE")
    assert again == path and path.with_suffix(".geojson").exists()


def test_stage_run_uses_params_and_dates(data_dir):
    run_dir = data_dir / "runs" / "r1"
    write_params(run_dir, "ro", "2026-05-20", "2026_07")
    s1_loss.run(run_dir, data_dir)
    assert len(read_loss_areas(run_dir / "s1_loss_areas.parquet")) == 1
    summary = json.loads((run_dir / "s1_summary.json").read_text())
    assert (summary["before"], summary["after"]) == ("2026_05_MAI", "2026_07_IULIE")


def test_stage_run_defaults_to_two_newest(data_dir):
    run_dir = data_dir / "runs" / "r2"
    s1_loss.run(run_dir, data_dir)
    assert (run_dir / "s1_loss_areas.parquet").exists()

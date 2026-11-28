"""Stage 1: detect forest loss between two Sentinel-2 snapshots [P1.3, P1.5, P1.6].

Inputs are the national 100 m snapshot rasters written by ``scripts/fetch_sentinel_snapshot.py``:
``<snapshot_dir>/sentinel2_forest_<label>.tif`` with band 1 = NDVI, band 2 = NBR, forest pixels
only, ``-9999`` where no clean observation exists.  ``snapshot_dir`` is
``FORESTGUARD_SNAPSHOT_DIR`` or ``<data_dir>/snapshots``.

A pixel is a loss candidate when it has real data in both snapshots and
``dNDVI < -NDVI_DROP``, ``dNBR < -NBR_DROP`` and ``NDVI_after < NDVI_AFTER_MAX``.  Candidates are
grouped by 8-connectivity; groups smaller than ``MIN_CELLS`` pixels are dropped as noise.  Each
group becomes one polygon (WGS84) in ``s1_loss_areas.parquet``.

Detection over the whole country takes a while, so results are cached per snapshot pair under
``<snapshot_dir>/loss_cache/``, keyed by the two rasters (size + mtime) and the thresholds.  A
run reuses the cache and copies the areas into its own folder.

The snapshot pair comes from ``<run_dir>/params.json`` (``{"before": label, "after": label}``),
else the two newest snapshot labels.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

import numpy as np
from shapely.geometry import shape
from shapely.ops import unary_union

from forestguard.config import Settings, get_settings

from .zone_lookup import LossArea, read_loss_areas, write_loss_areas

NODATA_MAX = -9000.0  # values below this are "no real data"
SNAPSHOT_RE = re.compile(r"^sentinel2_forest_(?P<label>\d{4}_\d{2}(?:_[A-Za-z]+)?)\.tif$")


def snapshot_dir(data_dir: Path) -> Path:
    env = os.environ.get("FORESTGUARD_SNAPSHOT_DIR")
    return Path(env) if env else Path(data_dir) / "snapshots"


def snapshot_path(snap_dir: Path, label: str) -> Path:
    return Path(snap_dir) / f"sentinel2_forest_{label}.tif"


def list_snapshots(snap_dir: Path) -> list[str]:
    """Snapshot labels found in ``snap_dir``, oldest first (labels start with YYYY_MM)."""
    if not Path(snap_dir).exists():
        return []
    labels = [m["label"] for p in Path(snap_dir).iterdir() if (m := SNAPSHOT_RE.match(p.name))]
    return sorted(labels)


def label_window(label: str) -> tuple[datetime, datetime]:
    """Calendar month a label like ``2026_05_MAI`` covers: (first day, last day)."""
    y, m = int(label[:4]), int(label[5:7])
    return datetime(y, m, 1), datetime(y, m, calendar.monthrange(y, m)[1])


def _cache_key(before: Path, after: Path, cfg: Settings) -> str:
    s1 = cfg.stage1
    parts = [
        *(f"{p.name}:{p.stat().st_size}:{p.stat().st_mtime_ns}" for p in (before, after)),
        f"{s1.NDVI_DROP}:{s1.NBR_DROP}:{s1.NDVI_AFTER_MAX}:{s1.MIN_CELLS}",
    ]
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:10]


def detect_loss(
    before_tif: Path, after_tif: Path, cfg: Settings | None = None
) -> tuple[list[LossArea], dict]:
    """Loss polygons between two snapshot rasters, largest first, plus summary stats."""
    import rasterio
    from rasterio.features import shapes
    from rasterio.warp import transform_geom
    from scipy import ndimage

    s1 = (cfg or get_settings()).stage1
    before_label = SNAPSHOT_RE.match(Path(before_tif).name)["label"]  # type: ignore[index]
    after_label = SNAPSHOT_RE.match(Path(after_tif).name)["label"]  # type: ignore[index]

    with rasterio.open(before_tif) as src:
        b_ndvi, b_nbr = src.read(1), src.read(2)
        transform, crs = src.transform, src.crs
    with rasterio.open(after_tif) as src:
        if src.transform != transform or src.shape != b_ndvi.shape:
            raise ValueError("snapshots must share the same grid")
        a_ndvi, a_nbr = src.read(1), src.read(2)

    valid = (b_ndvi > NODATA_MAX) & (a_ndvi > NODATA_MAX) & (b_nbr > NODATA_MAX) & (
        a_nbr > NODATA_MAX
    )
    d_ndvi = np.where(valid, a_ndvi - b_ndvi, 0.0).astype(np.float32)
    d_nbr = np.where(valid, a_nbr - b_nbr, 0.0).astype(np.float32)
    cand = valid & (d_ndvi < -s1.NDVI_DROP) & (d_nbr < -s1.NBR_DROP) & (a_ndvi < s1.NDVI_AFTER_MAX)

    labels, n = ndimage.label(cand, structure=np.ones((3, 3)))
    sizes = ndimage.sum(cand, labels, index=np.arange(1, n + 1)) if n else np.array([])
    keep_ids = np.where(sizes >= s1.MIN_CELLS)[0] + 1
    kept = np.where(np.isin(labels, keep_ids), labels, 0).astype(np.int32)

    cell_ha = abs(transform.a * transform.e) / 10_000.0
    t_before = label_window(before_label)[1]
    t_after = label_window(after_label)[1]

    # One polygon per group: vectorise the labelled raster and union the pieces per label.
    pieces: dict[int, list] = {}
    for geom, val in shapes(kept, mask=kept > 0, transform=transform, connectivity=8):
        pieces.setdefault(int(val), []).append(shape(geom))

    objs = ndimage.find_objects(kept)
    zones: list[tuple[float, LossArea]] = []
    for lab in keep_ids:
        sl = objs[lab - 1]
        m = kept[sl] == lab
        n_cells = int(m.sum())
        mean_dn = float(d_ndvi[sl][m].mean())
        mean_db = float(d_nbr[sl][m].mean())
        poly = unary_union(pieces[int(lab)])
        geom = shape(transform_geom(crs, "EPSG:4326", poly.__geo_interface__, precision=7))
        # Confidence: how far the drop goes past the thresholds, and how big the patch is.
        strength = min(1.0, (-mean_dn / (2 * s1.NDVI_DROP) + -mean_db / (2 * s1.NBR_DROP)) / 2)
        size_f = min(1.0, n_cells / (4 * s1.MIN_CELLS))
        zones.append(
            (
                n_cells * cell_ha,
                LossArea(
                    loss_id="",
                    geom=geom,
                    area_ha=round(n_cells * cell_ha, 2),
                    t_before=t_before,
                    t_after=t_after,
                    method="ndvi+nbr",
                    mean_delta=round(mean_dn, 4),
                    confidence=round(0.5 * strength + 0.5 * size_f, 3),
                ),
            )
        )
    zones.sort(key=lambda z: (-z[0], z[1].geom.centroid.x))
    out = []
    for i, (_, z) in enumerate(zones, start=1):
        z.loss_id = f"S2-{after_label[:7].replace('_', '')}-{i:04d}"
        out.append(z)

    stats = {
        "before": before_label,
        "after": after_label,
        "valid_cells": int(valid.sum()),
        "candidate_cells": int(cand.sum()),
        "groups": int(n),
        "zones": len(out),
        "loss_ha": round(sum(z.area_ha for z in out), 2),
        "thresholds": s1.model_dump(),
    }
    return out, stats


def write_geojson(zones: list[LossArea], path: Path) -> None:
    feats = [
        {
            "type": "Feature",
            "id": z.loss_id,
            "properties": {
                "loss_id": z.loss_id,
                "area_ha": z.area_ha,
                "mean_delta": z.mean_delta,
                "confidence": z.confidence,
                "t_before": z.t_before.date().isoformat(),
                "t_after": z.t_after.date().isoformat(),
            },
            "geometry": z.geom.__geo_interface__,
        }
        for z in zones
    ]
    Path(path).write_text(json.dumps({"type": "FeatureCollection", "features": feats}))


def cached_loss(
    data_dir: Path,
    before: str,
    after: str,
    cfg: Settings | None = None,
    force: bool = False,
) -> tuple[Path, dict]:
    """Cached ``s1_loss_areas`` parquet for a snapshot pair (computed on a miss)."""
    cfg = cfg or get_settings()
    snap = snapshot_dir(data_dir)
    b_tif, a_tif = snapshot_path(snap, before), snapshot_path(snap, after)
    for p in (b_tif, a_tif):
        if not p.exists():
            raise FileNotFoundError(f"snapshot not found: {p}")
    cache = snap / "loss_cache"
    stem = f"loss_{before}_vs_{after}_{_cache_key(b_tif, a_tif, cfg)}"
    parquet, meta = cache / f"{stem}.parquet", cache / f"{stem}.json"
    if parquet.exists() and meta.exists() and not force:
        return parquet, json.loads(meta.read_text())

    zones, stats = detect_loss(b_tif, a_tif, cfg)
    cache.mkdir(parents=True, exist_ok=True)
    write_loss_areas(zones, parquet)
    write_geojson(zones, cache / f"{stem}.geojson")
    stats["created_at"] = datetime.now().isoformat(timespec="seconds")
    meta.write_text(json.dumps(stats, indent=2))
    return parquet, stats


def match_label(value: str, labels: list[str]) -> str:
    """Snapshot label for ``value``: a label itself, or a date / month (``YYYY-MM[-DD]``)."""
    if value in labels:
        return value
    ym = value.replace("-", "_")[:7]
    hits = [lb for lb in labels if lb.startswith(ym)]
    if not hits:
        raise FileNotFoundError(f"no snapshot for {value!r}; available: {labels}")
    return hits[0]


def resolve_pair(run_dir: Path, data_dir: Path) -> tuple[str, str]:
    labels = list_snapshots(snapshot_dir(data_dir))
    params = Path(run_dir) / "params.json"
    if params.exists():
        p = json.loads(params.read_text())
        if p.get("before") and p.get("after"):
            return match_label(p["before"], labels), match_label(p["after"], labels)
    if len(labels) < 2:
        raise FileNotFoundError(
            f"stage 1 needs two snapshots in {snapshot_dir(data_dir)}, found {labels}"
        )
    return labels[-2], labels[-1]


def run(run_dir: Path, data_dir: Path) -> None:
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    before, after = resolve_pair(run_dir, data_dir)
    parquet, stats = cached_loss(data_dir, before, after)
    shutil.copyfile(parquet, run_dir / "s1_loss_areas.parquet")
    (run_dir / "s1_summary.json").write_text(json.dumps(stats, indent=2))
    # sanity check: the copy must read back in the stage-1 layout
    read_loss_areas(run_dir / "s1_loss_areas.parquet")

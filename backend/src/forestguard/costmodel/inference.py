"""Polygon -> terrain features (the exact costdata code path) -> feature row -> prediction."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from collections import OrderedDict
from pathlib import Path

import shapely
from rasterio.warp import transform_geom
from shapely.geometry import mapping, shape

from forestguard.costdata.config import Config
from forestguard.costdata.dem import DemInvalid, DemSource
from forestguard.costdata.io import HttpError
from forestguard.costdata.stages.build import TERRAIN_COLS
from forestguard.costdata.stages.terrain import terrain_features
from forestguard.costmodel import TASKS, features, registry
from forestguard.costmodel.config import CostModelConfig

ROMANIA_BBOX = (20.2, 43.5, 29.9, 48.4)  # lon_min, lat_min, lon_max, lat_max
STAND_FIELDS = (
    "volume_net_m3",
    "volume_gross_m3",
    "apv_area_ha",
    "volume_per_ha_m3",
    "share_resinous",
    "share_beech",
    "share_oak",
    "share_other_hardwood",
    "share_softwood_broadleaf",
    "share_species_unknown",
    "dominant_species",
    "extraction_distance_m",
    "haul_km",
    "skidding_distance_class_m",
    "harvest_year",
    "ds_code",
)


class InferenceError(ValueError):
    """Bad input (invalid geometry, no DEM coverage...): HTTP 422."""


class DemUnavailable(RuntimeError):
    """DEM tiles cannot be obtained: HTTP 502."""


class NoActiveModel(RuntimeError):
    """No active model for a task: HTTP 503."""

    def __init__(self, task: str):
        super().__init__(f"no active '{task}' cost model; train and activate one first")
        self.task = task


def parse_geometry(geojson: dict):
    """GeoJSON (WGS84) -> valid shapely Polygon/MultiPolygon inside the Romania bbox."""
    try:
        if geojson.get("type") not in ("Polygon", "MultiPolygon"):
            raise InferenceError("geometry must be a Polygon or MultiPolygon")
        geom = shape(geojson)
    except InferenceError:
        raise
    except Exception as e:
        raise InferenceError(f"invalid GeoJSON geometry: {e}") from e
    if geom.is_empty:
        raise InferenceError("geometry is empty")
    if not geom.is_valid:
        geom = geom.buffer(0)
        if geom.is_empty or not geom.is_valid:
            raise InferenceError("geometry is invalid and cannot be repaired")
    w, s, e, n = geom.bounds
    if not all(math.isfinite(v) for v in (w, s, e, n)):
        raise InferenceError("geometry has non-finite coordinates")
    if w < ROMANIA_BBOX[0] or e > ROMANIA_BBOX[2] or s < ROMANIA_BBOX[1] or n > ROMANIA_BBOX[3]:
        raise InferenceError("geometry lies outside Romania")
    return geom


_cache: OrderedDict[str, dict] = OrderedDict()
CACHE_SIZE = 256


def terrain_for(geom4326, cd: Config, cfg: CostModelConfig) -> dict:
    """Terrain features of a WGS84 polygon: ``{"features": {agg_*}, "flags", "area_ha", ...}``.

    Same code path as ``costdata.stages.terrain.run``: ``DemSource.window`` around the polygon
    plus halo, then ``terrain_features``; keys get the ``agg_`` prefix of the training table.
    """
    try:
        dem = DemSource(cd.dem, cd.paths.raw)
    except DemInvalid as e:
        raise DemUnavailable(str(e)) from e
    gj = transform_geom("EPSG:4326", dem.crs, mapping(geom4326))
    geom = shape(gj)
    area_ha = geom.area / 1e4
    if area_ha > cfg.max_area_ha:
        raise InferenceError(f"area {area_ha:.0f} ha exceeds the limit of {cfg.max_area_ha:.0f} ha")
    key = hashlib.sha256(
        json.dumps([shapely.to_wkt(geom, rounding_precision=3), dem.version, cd.terrain]).encode()
    ).hexdigest()
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    halo = float(cd.dem["halo_m"])
    x0, y0, x1, y1 = geom.bounds
    try:
        z, transform, tiles = dem.window((x0 - halo, y0 - halo, x1 + halo, y1 + halo))
    except (HttpError, DemInvalid, OSError) as e:
        raise DemUnavailable(f"DEM tiles unavailable: {e}") from e
    raw = terrain_features(z, transform, dem.res, geom, cd.terrain)
    flags = list(raw.get("terrain_flags", []))
    if "dem_no_coverage" in flags or (raw.get("nodata_fraction") or 0) > cfg.max_nodata_fraction:
        raise InferenceError("DEM coverage of the polygon is insufficient (> 50 % NoData)")
    nan = float("nan")
    out = {f"agg_{c}": (raw.get(c) if raw.get(c) is not None else nan) for c in TERRAIN_COLS}
    out["agg_area_ha"] = area_ha
    result = {
        "features": out,
        "flags": flags,
        "area_ha": area_ha,
        "dem_version": dem.version,
        "terrain_version": str(cd.terrain["version"]),
        "dem_tiles": tiles,
    }
    _cache[key] = result
    while len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return result


def build_row(terrain: dict, stand: dict | None) -> dict:
    """Terrain + optional stand fields. Missing stays NaN/None (never zero-filled)."""
    row: dict = dict(terrain["features"])
    s = {k: v for k, v in (stand or {}).items() if k in STAND_FIELDS and v is not None}
    if s.get("harvest_year") is None:
        s["harvest_year"] = dt.date.today().year
    if "volume_per_ha_m3" not in s and s.get("volume_net_m3") and s.get("apv_area_ha"):
        s["volume_per_ha_m3"] = s["volume_net_m3"] / s["apv_area_ha"]
    row.update(s)
    return row


def predict_row(row: dict, terrain: dict, tasks: list[str], models_dir: Path) -> dict[str, dict]:
    """Score one feature row with the active model of every task."""
    out: dict[str, dict] = {}
    for task in tasks:
        loaded = registry.load_active(models_dir, task)
        if loaded is None:
            raise NoActiveModel(task)
        model_id, model, card = loaded
        X = features.build_frame([row], model.fs)
        q = model.predict_quantiles(X).iloc[0]
        flags = list(terrain["flags"])
        extrap = model.out_of_range(X)
        if extrap:
            flags.append("extrapolated")
        dv = card.get("dataset_dem_version")
        if dv and dv != terrain["dem_version"]:
            flags.append("dem_version_mismatch")
        if card.get("insufficient_data"):
            flags.append("insufficient_training_data")
        out[task] = {
            "model_id": model_id,
            "p10": float(q["p10"]),
            "p50": float(q["p50"]),
            "p90": float(q["p90"]),
            "unit": "RON/m3",
            "drivers": model.drivers(X),
            "flags": sorted(set(flags)),
            "extrapolated_features": extrap,
        }
    return out


def require_active(models_dir: Path, tasks: list[str]) -> None:
    for t in tasks:
        if t not in TASKS:
            raise InferenceError(f"unknown task {t!r}")
        if registry.active_id(models_dir, t) is None:
            raise NoActiveModel(t)

"""Stage 4 - terrain features per observation geometry [spec stage 8, schema 5.6].

For each geometry in ``obs_geometry.parquet`` (the union of an observation's accepted UAs) the
DEM is warped to a 30 m EPSG:3844 window with a ``dem.halo_m`` margin, derivatives are computed
on the whole window (so parcel edges never touch the array border), then zonal statistics are
taken inside the polygon. Results are cached in ``50_features/ua_terrain.parquet`` keyed by
(``geom_hash``, ``dem_version``, ``terrain_version``); only new keys are computed.

Pixel rule: cell centre inside polygon; polygons with no such cell use all touched cells and get
``ua_smaller_than_cell``. Elevations come from a DSM (canopy included) [R-DEM-3].
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import shapely
from rasterio.features import geometry_mask
from scipy import ndimage

from forestguard.costdata.config import Config
from forestguard.costdata.dem import DemSource
from forestguard.costdata.io import write_manifest, write_parquet

log = logging.getLogger(__name__)

TERRAIN_SCHEMA = pa.schema(
    [
        ("geom_hash", pa.string()),
        ("dem_version", pa.string()),
        ("terrain_version", pa.string()),
        *[
            (c, pa.float32())
            for c in (
                "elev_min",
                "elev_max",
                "elev_mean",
                "elev_median",
                "elev_std",
                "elev_range",
                "slope_mean",
                "slope_median",
                "slope_max",
                "slope_std",
                "slope_p90",
                "slope_pct_gt_10",
                "slope_pct_gt_20",
                "slope_pct_gt_30",
                "slope_pct_gt_35",
                "slope_mean_smooth",
                "slope_mean_interior",
                "tri_mean",
                "tri_p90",
                "tpi_mean_r300",
                "tpi_std_r300",
                "northness_mean",
                "eastness_mean",
                "aspect_circ_mean_deg",
                "aspect_concentration",
                "flat_fraction",
                "relief_r1000_mean",
                "hypsometric_integral",
                "valid_cell_coverage",
                "nodata_fraction",
                "edge_cell_fraction",
            )
        ],
        ("dem_surface_type", pa.string()),
        ("dem_tiles", pa.list_(pa.string())),
        ("terrain_flags", pa.list_(pa.string())),
        ("computed_at", pa.timestamp("us")),  # naive UTC
    ]
)


# --- derivatives (pure numpy, unit-tested on synthetic planes) -----------------------------------


def horn(z: np.ndarray, res: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Horn (1981) slope (deg), aspect (deg clockwise from north, downslope), dz/dx, dz/dy."""
    p = np.pad(z, 1, constant_values=np.nan)
    a, b, c = p[:-2, :-2], p[:-2, 1:-1], p[:-2, 2:]
    d, f = p[1:-1, :-2], p[1:-1, 2:]
    g, h, i = p[2:, :-2], p[2:, 1:-1], p[2:, 2:]
    dzdx = ((c + 2 * f + i) - (a + 2 * d + g)) / (8 * res)  # towards east
    dzdy = ((a + 2 * b + c) - (g + 2 * h + i)) / (8 * res)  # towards north (row 0 = north)
    slope = np.degrees(np.arctan(np.hypot(dzdx, dzdy)))
    aspect = (np.degrees(np.arctan2(-dzdx, -dzdy)) + 360.0) % 360.0
    return slope, aspect, np.stack([dzdx, dzdy])


def tri(z: np.ndarray) -> np.ndarray:
    """Riley et al. (1999) terrain ruggedness index (m)."""
    p = np.pad(z, 1, constant_values=np.nan)
    acc = np.zeros_like(z, dtype=np.float64)
    for dy in (-1, 0, 1):
        for dx in (-1, 0, 1):
            if dy or dx:
                nb = p[1 + dy : 1 + dy + z.shape[0], 1 + dx : 1 + dx + z.shape[1]]
                acc += (nb - z) ** 2
    return np.sqrt(acc).astype(np.float32)


def _disk(r_cells: float, inner: float = 0.0) -> np.ndarray:
    n = int(math.ceil(r_cells))
    yy, xx = np.mgrid[-n : n + 1, -n : n + 1]
    d = np.hypot(yy, xx)
    return (d <= r_cells) & (d >= inner)


def nan_mean_filter(z: np.ndarray, footprint: np.ndarray) -> np.ndarray:
    """Mean over the footprint; NaN where any cell of the footprint is NoData (no extrapolation)."""
    valid = ~np.isnan(z)
    k = footprint.astype(np.float64)
    s = ndimage.convolve(np.where(valid, z, 0.0).astype(np.float64), k, mode="constant")
    n = ndimage.convolve(valid.astype(np.float64), k, mode="constant")
    out = s / np.where(n > 0, n, np.nan)
    out[n < k.sum() - 0.5] = np.nan
    return out.astype(np.float32)


def relief(z: np.ndarray, r_cells: float) -> np.ndarray:
    fp = _disk(r_cells)
    filled_hi = np.where(np.isnan(z), -np.inf, z)
    filled_lo = np.where(np.isnan(z), np.inf, z)
    out = ndimage.maximum_filter(
        filled_hi, footprint=fp, mode="constant", cval=-np.inf
    ) - ndimage.minimum_filter(filled_lo, footprint=fp, mode="constant", cval=np.inf)
    out = out.astype(np.float32)
    out[~np.isfinite(out)] = np.nan
    return out


# --- zonal statistics ----------------------------------------------------------------------------


def _q(v: np.ndarray, q: float) -> float | None:
    return float(np.percentile(v, q)) if v.size else None


def _f(x) -> float | None:
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else float(x)


def terrain_features(z: np.ndarray, transform, res: float, geom, cfg_terrain: dict) -> dict:
    """All terrain features of one polygon from an elevation window (NaN = NoData)."""
    flags: list[str] = []
    slope, aspect, _ = horn(z, res)
    smooth = nan_mean_filter(z, np.ones((3, 3), bool))
    slope_s, _, _ = horn(smooth, res)
    tri_a = tri(z)
    tpi = z - nan_mean_filter(z, _disk(300 / res, inner=60 / res))
    rel = relief(z, 1000 / res)

    shape = z.shape
    mask = ~geometry_mask([shapely.geometry.mapping(geom)], shape, transform, all_touched=False)
    if not mask.any():
        mask = ~geometry_mask([shapely.geometry.mapping(geom)], shape, transform, all_touched=True)
        flags.append("ua_smaller_than_cell")
    inner = geom.buffer(-res)
    imask = (
        ~geometry_mask([shapely.geometry.mapping(inner)], shape, transform)
        if not inner.is_empty
        else np.zeros(shape, bool)
    )

    total = int(mask.sum())
    ok = mask & ~np.isnan(z)
    n = int(ok.sum())
    nodata = 1 - n / total if total else 1.0
    out: dict = {
        "valid_cell_coverage": float(n),
        "nodata_fraction": nodata,
        "edge_cell_fraction": max(0.0, 1 - inner.area / geom.area) if geom.area else 1.0,
    }
    if n == 0:
        flags.append("dem_no_coverage")
        out["terrain_flags"] = flags
        return out
    if nodata > 0.5:
        flags.append("dem_insufficient")
    elif nodata > 0.2:
        flags.append("dem_partial")

    e = z[ok].astype(np.float64)
    s = slope[ok & ~np.isnan(slope)].astype(np.float64)
    emin, emax, emean = e.min(), e.max(), e.mean()
    out.update(
        {
            "elev_min": emin,
            "elev_max": emax,
            "elev_mean": emean,
            "elev_median": _q(e, 50),
            "elev_std": e.std(),
            "elev_range": emax - emin,
            "hypsometric_integral": (emean - emin) / (emax - emin) if emax > emin else None,
        }
    )
    if s.size:
        out.update(
            {
                "slope_mean": s.mean(),
                "slope_median": _q(s, 50),
                "slope_max": s.max(),
                "slope_std": s.std(),
                "slope_p90": _q(s, 90),
            }
        )
        for t in cfg_terrain.get("slope_thresholds_deg", [10, 20, 30, 35]):
            out[f"slope_pct_gt_{int(t)}"] = 100.0 * float((s > t).mean())
        flat = s < float(cfg_terrain.get("flat_slope_deg", 1.0))
        out["flat_fraction"] = float(flat.mean())
        asp = aspect[ok & ~np.isnan(slope)][~flat]
        if asp.size:
            rad = np.radians(asp)
            cn, sn = np.cos(rad).mean(), np.sin(rad).mean()
            out.update(
                {
                    "northness_mean": cn,
                    "eastness_mean": sn,
                    "aspect_circ_mean_deg": (math.degrees(math.atan2(sn, cn)) + 360) % 360,
                    "aspect_concentration": math.hypot(cn, sn),
                }
            )
    else:
        flags.append("no_slope_cells")
    for name, arr, m in (
        ("slope_mean_smooth", slope_s, ok),
        ("slope_mean_interior", slope, imask & ~np.isnan(z)),
        ("relief_r1000_mean", rel, ok),
    ):
        v = arr[m & ~np.isnan(arr)]
        out[name] = float(v.mean()) if v.size else None
    t = tri_a[ok & ~np.isnan(tri_a)]
    if t.size:
        out.update({"tri_mean": t.mean(), "tri_p90": _q(t, 90)})
    tp = tpi[ok & ~np.isnan(tpi)]
    if tp.size:
        out.update({"tpi_mean_r300": tp.mean(), "tpi_std_r300": tp.std()})
    out["terrain_flags"] = flags
    return {k: (_f(v) if k != "terrain_flags" else v) for k, v in out.items()}


# --- stage ---------------------------------------------------------------------------------------


def run(cfg: Config, force: bool = False, offline: bool = False) -> dict[str, int]:
    started = datetime.now(UTC)
    geoms_path = cfg.paths.interim / "obs_geometry.parquet"
    out_path = cfg.paths.features / "ua_terrain.parquet"
    geoms = pq.read_table(geoms_path).to_pylist() if geoms_path.exists() else []
    tv = str(cfg.terrain["version"])
    existing = pq.read_table(out_path).to_pylist() if out_path.exists() else []

    todo = {g["geom_hash"]: g for g in geoms}
    if not todo:
        write_parquet(
            pa.Table.from_pylist(existing, schema=TERRAIN_SCHEMA),
            out_path,
            sort_by=["geom_hash", "dem_version", "terrain_version"],
        )
        write_manifest(cfg.paths.features, "terrain", "empty", {"computed": 0}, started)
        return {"computed": 0, "cached": len(existing)}
    dem = DemSource(cfg.dem, cfg.paths.raw, offline=offline)
    have = {(r["geom_hash"], r["dem_version"], r["terrain_version"]) for r in existing}
    if force:
        existing = [
            r
            for r in existing
            if r["geom_hash"] not in todo
            or r["dem_version"] != dem.version
            or r["terrain_version"] != tv
        ]
        have = set()
    halo = float(cfg.dem["halo_m"])
    new_rows = []
    for gh, g in sorted(todo.items()):
        if (gh, dem.version, tv) in have:
            continue
        geom = shapely.from_wkb(g["geometry"])
        x0, y0, x1, y1 = geom.bounds
        z, transform, tiles = dem.window((x0 - halo, y0 - halo, x1 + halo, y1 + halo))
        feats = terrain_features(z, transform, dem.res, geom, cfg.terrain)
        new_rows.append(
            {
                "geom_hash": gh,
                "dem_version": dem.version,
                "terrain_version": tv,
                **feats,
                "dem_surface_type": cfg.dem.get("surface_type", "DSM"),
                "dem_tiles": tiles,
                "computed_at": datetime.now(UTC).replace(tzinfo=None),
            }
        )
        log.info("terrain %s: %s", gh[:12], feats.get("terrain_flags"))
    rows = existing + new_rows
    write_parquet(
        pa.Table.from_pylist(rows, schema=TERRAIN_SCHEMA),
        out_path,
        sort_by=["geom_hash", "dem_version", "terrain_version"],
    )
    counts = {"computed": len(new_rows), "cached": len(rows) - len(new_rows)}
    write_manifest(
        cfg.paths.features,
        "terrain",
        f"{dem.version}|{tv}",
        counts,
        started,
        dem_version=dem.version,
        terrain_version=tv,
    )
    return counts

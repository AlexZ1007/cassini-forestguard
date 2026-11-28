"""DEM access: Copernicus GLO-30 tiles (downloaded on demand) or one local GeoTIFF [spec stage 7].

``DemSource.window(bounds)`` returns elevation (float32, NaN = NoData) on a grid in the work CRS,
aligned to multiples of the resolution, warped from the source with bilinear resampling.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject, transform_bounds

from forestguard.costdata.io import HttpError, http_get, sha256_file


class DemInvalid(RuntimeError):
    pass


def glo30_tile_name(lat: int, lon: int) -> str:
    ns = f"N{lat:02d}" if lat >= 0 else f"S{-lat:02d}"
    ew = f"E{lon:03d}" if lon >= 0 else f"W{-lon:03d}"
    return f"Copernicus_DSM_COG_10_{ns}_00_{ew}_00_DEM"


def check_elevation_file(path: Path) -> None:
    """Reject rasters that cannot hold elevations (e.g. an 8/16-bit visual export)."""
    with rasterio.open(path) as d:
        dt = np.dtype(d.dtypes[0])
        a = d.read(1, out_shape=(min(d.height, 512), min(d.width, 512)))
        if np.issubdtype(dt, np.integer):
            top = np.iinfo(dt).max
            valid = a[a != (d.nodata if d.nodata is not None else -1)]
            frac = float((valid == top).mean()) if valid.size else 0.0
            if frac > 0.05:
                raise DemInvalid(
                    f"{path.name}: {frac:.0%} of pixels are at the {dt} maximum ({top}); the file "
                    "holds clipped/scaled values, not elevations in metres. Export the DEM as "
                    "FLOAT32 or use dem.source = 'glo30'."
                )
        if d.count > 1 and d.colorinterp and "red" in str(d.colorinterp[0]).lower():
            raise DemInvalid(f"{path.name}: RGB visualization, not elevation")


@dataclass
class DemSource:
    cfg: dict
    raw_dir: Path
    offline: bool = False
    tiles_status: dict[str, str] = field(default_factory=dict)

    def __post_init__(self):
        self.kind = self.cfg.get("source", "glo30")
        self.crs = self.cfg["work_crs"]
        self.res = float(self.cfg["resolution_m"])
        if self.kind == "file":
            p = Path(self.cfg["file"])
            if not p.exists():
                raise DemInvalid(f"dem.file not found: {p}")
            check_elevation_file(p)
            self.version = f"file-{sha256_file(p)[:12]}"
        else:
            self.version = "glo30-cop30"
            self.tile_dir = self.raw_dir / "dem" / "glo30"
            idx = self.tile_dir / "tiles.json"
            if idx.exists():
                self.tiles_status = json.loads(idx.read_text(encoding="utf-8"))

    # --- tiles ------------------------------------------------------------------------------

    def _tile(self, name: str) -> Path | None:
        path = self.tile_dir / f"{name}.tif"
        if path.exists():
            return path
        if self.tiles_status.get(name) == "absent" or self.offline:
            return None
        url = f"{self.cfg['glo30_url'].rstrip('/')}/{name}/{name}.tif"
        try:
            http_get(url, timeout=300, max_retries=4, rate_per_s=5, dest=path)
            with rasterio.open(path) as d:  # verify it opens and is geographic
                if not d.crs or d.crs.to_epsg() != 4326:
                    raise DemInvalid(f"unexpected CRS {d.crs} in {name}")
            self.tiles_status[name] = "ok"
        except HttpError as e:
            if e.status in (403, 404):  # sea / outside coverage
                self.tiles_status[name] = "absent"
                path = None
            else:
                raise
        self.tile_dir.mkdir(parents=True, exist_ok=True)
        (self.tile_dir / "tiles.json").write_text(
            json.dumps(self.tiles_status, indent=1, sort_keys=True), encoding="utf-8"
        )
        return path

    def sources_for(self, bounds_4326: tuple[float, float, float, float]) -> list[tuple[str, Path]]:
        if self.kind == "file":
            return [(Path(self.cfg["file"]).name, Path(self.cfg["file"]))]
        w, s, e, n = bounds_4326
        out = []
        for lat in range(math.floor(s), math.floor(n) + 1):
            for lon in range(math.floor(w), math.floor(e) + 1):
                name = glo30_tile_name(lat, lon)
                if (p := self._tile(name)) is not None:
                    out.append((name, p))
        return out

    # --- window -----------------------------------------------------------------------------

    def window(self, bounds: tuple[float, float, float, float]):
        """Elevation grid covering ``bounds`` (work CRS). Returns (array, transform, tiles)."""
        r = self.res
        x0, y0 = math.floor(bounds[0] / r) * r, math.floor(bounds[1] / r) * r
        x1, y1 = math.ceil(bounds[2] / r) * r, math.ceil(bounds[3] / r) * r
        width, height = int(round((x1 - x0) / r)), int(round((y1 - y0) / r))
        transform = from_origin(x0, y1, r, r)
        out = np.full((height, width), np.nan, dtype=np.float32)
        b4326 = transform_bounds(self.crs, "EPSG:4326", x0, y0, x1, y1, densify_pts=21)
        used = []
        for name, path in self.sources_for(b4326):
            tmp = np.full_like(out, np.nan)
            with rasterio.open(path) as src:
                reproject(
                    source=rasterio.band(src, 1),
                    destination=tmp,
                    src_nodata=src.nodata,
                    dst_transform=transform,
                    dst_crs=self.crs,
                    dst_nodata=np.nan,
                    resampling=Resampling.bilinear,
                )
            fill = np.isnan(out) & ~np.isnan(tmp)
            if fill.any():
                out[fill] = tmp[fill]
                used.append(name)
        return out, transform, used

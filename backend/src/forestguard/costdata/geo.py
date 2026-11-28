"""Geometry helpers: validation, reprojection to the work CRS, metrics and hashes [spec stage 6]."""

from __future__ import annotations

import hashlib
import json
import math

import shapely
from rasterio.crs import CRS
from rasterio.warp import transform_geom
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.geometry.base import BaseGeometry

ROMANIA_BBOX_4326 = (20.0, 43.5, 30.0, 48.5)
SLIVER_M2 = 1.0


def polygonal(g: BaseGeometry) -> MultiPolygon | None:
    """Polygonal parts only, as a MultiPolygon (None if nothing is left)."""
    if g is None or g.is_empty:
        return None
    if isinstance(g, Polygon):
        return MultiPolygon([g])
    if isinstance(g, MultiPolygon):
        return g
    parts = [p for p in getattr(g, "geoms", []) if isinstance(p, (Polygon, MultiPolygon))]
    polys = [q for p in parts for q in (p.geoms if isinstance(p, MultiPolygon) else [p])]
    return MultiPolygon(polys) if polys else None


def clean(geojson_geom: dict | None) -> tuple[MultiPolygon | None, bool, str]:
    """GeoJSON (EPSG:4326) -> valid MultiPolygon in 4326, was-valid flag, repair label."""
    if not geojson_geom:
        return None, False, "none"
    g = shape(geojson_geom)
    valid = g.is_valid
    repair = "none"
    if not valid:
        g = shapely.make_valid(g)
        repair = "make_valid"
    return polygonal(g), valid, repair


def to_crs(g: BaseGeometry, src: str, dst: str) -> MultiPolygon | None:
    out = shape(transform_geom(src, dst, mapping(g)))
    out = polygonal(out if out.is_valid else shapely.make_valid(out))
    if out is None:
        return None
    parts = [p for p in out.geoms if p.area >= SLIVER_M2]
    return MultiPolygon(parts) if parts else None


def geom_hash(g: BaseGeometry) -> str:
    """SHA-256 of normalized WKB, coordinates rounded to 0.01 m (feature cache key)."""
    norm = shapely.normalize(shapely.set_precision(g, 0.01))
    return hashlib.sha256(shapely.to_wkb(norm, hex=False)).hexdigest()


def metrics(g: MultiPolygon) -> dict:
    area, perim = g.area, g.length
    c = g.centroid
    rp = g.representative_point()
    return {
        "area_ha": area / 10_000,
        "perimeter_m": perim,
        "compactness": (4 * math.pi * area / perim**2) if perim else None,
        "n_parts": len(g.geoms),
        "centroid_x": c.x,
        "centroid_y": c.y,
        "centroid_in_polygon": bool(g.contains(c)),
        "rep_x": rp.x,
        "rep_y": rp.y,
    }


def crs_projjson(epsg_code: str) -> dict | None:
    try:
        return json.loads(CRS.from_user_input(epsg_code)._projjson())
    except Exception:  # noqa: BLE001 - metadata is best-effort
        return None

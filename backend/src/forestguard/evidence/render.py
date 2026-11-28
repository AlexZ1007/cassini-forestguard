"""map.png (Pillow) and imagery crops."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import urllib.request
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageDraw

from forestguard.api.schemas import CaseDetail, Journey, VehicleTrace

from .geo import circle_polygon

W, H, PAD = 1000, 700, 50
BG = (238, 241, 236)
_ROUTE_COLORS = [(31, 94, 179), (156, 39, 176), (0, 121, 107), (230, 126, 34)]
_STOP_COLORS = {"deposit": (255, 160, 0), "border": (211, 47, 47), "other": (96, 125, 139)}


def zone_ring(case: CaseDetail) -> list[tuple[float, float]]:
    geom = case.zone.geometry
    coords = geom.coordinates
    ring = coords[0] if geom.type == "Polygon" else coords[0][0]
    return [(c[0], c[1]) for c in ring]


def case_bbox(case: CaseDetail, journey: Journey | None,
              traces: list[VehicleTrace], radius_m: float) -> tuple[float, float, float, float]:
    pts = list(zone_ring(case))
    for p in case.permits:
        pts.extend((c[0], c[1]) for c in circle_polygon(p.lon, p.lat, radius_m, 8))
    if journey:
        for leg in journey.legs:
            pts.extend((q.lon, q.lat) for q in leg.path)
        pts.extend((s.lon, s.lat) for s in journey.stops)
    for t in traces:
        pts.extend((q.lon, q.lat) for q in t.route)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


# --- basemap ----------------------------------------------------------------
# Raster XYZ tiles drawn under the case geometry. Override the source with
# FORESTGUARD_BASEMAP_URL (an {z}/{x}/{y} template); set it to "off" to disable.
# FORESTGUARD_BASEMAP_ATTRIBUTION sets the credit line for a custom source.
# Tiles are cached under FORESTGUARD_TILE_CACHE (default ~/.cache/forestguard/tiles).
DEFAULT_BASEMAP_URL = "https://a.tile.opentopomap.org/{z}/{x}/{y}.png"
DEFAULT_ATTRIBUTION = (
    "Map data (c) OpenStreetMap contributors, SRTM | Map style (c) OpenTopoMap (CC-BY-SA)"
)
TILE = 256
_MAX_ZOOM = 16  # OpenTopoMap serves up to z17


def basemap_attribution() -> str:
    return os.environ.get("FORESTGUARD_BASEMAP_ATTRIBUTION", DEFAULT_ATTRIBUTION)

TileFetcher = Callable[[int, int, int], "Image.Image | None"]


def _cache_dir() -> Path:
    root = os.environ.get("FORESTGUARD_TILE_CACHE")
    if root:
        return Path(root)
    return Path.home() / ".cache" / "forestguard" / "tiles"


def basemap_fetcher() -> TileFetcher | None:
    """Tile fetcher for the configured basemap, or None when disabled."""
    url = os.environ.get("FORESTGUARD_BASEMAP_URL", DEFAULT_BASEMAP_URL).strip()
    if not url or url.lower() == "off":
        return None
    key = hashlib.sha1(url.encode()).hexdigest()[:10]
    failed = False

    def fetch(z: int, x: int, y: int) -> Image.Image | None:
        nonlocal failed
        path = _cache_dir() / key / str(z) / str(x) / f"{y}.png"
        if path.exists():
            try:
                return Image.open(path).convert("RGB")
            except OSError:
                pass
        if failed:  # one network failure -> stop trying for this render
            return None
        req = urllib.request.Request(url.format(z=z, x=x, y=y),
                                     headers={"User-Agent": "ForestGuard/0.1"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                data = r.read()
            im = Image.open(io.BytesIO(data)).convert("RGB")
        except Exception:  # noqa: BLE001 - offline / tile server error: plain background
            failed = True
            return None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        except OSError:
            pass
        return im

    return fetch


def _merc(lon: float, lat: float, z: int) -> tuple[float, float]:
    """WGS84 -> global Web Mercator pixel coordinates at zoom z."""
    n = TILE * 2**z
    lat = max(min(lat, 85.0511), -85.0511)
    x = (lon + 180.0) / 360.0 * n
    rad = math.radians(lat)
    y = (1 - math.log(math.tan(rad) + 1 / math.cos(rad)) / math.pi) / 2 * n
    return x, y


def render_map(case: CaseDetail, journey: Journey | None, traces: list[VehicleTrace],
               radius_m: float, fetch_tile: TileFetcher | bool | None = True) -> bytes:
    """Overview map: basemap tiles + zone, permits, routes, stops, border events.

    ``fetch_tile=True`` uses the configured basemap (see ``basemap_fetcher``);
    ``None``/``False`` draws a plain background; a callable is used as the fetcher.
    """
    if fetch_tile is True:
        fetch_tile = basemap_fetcher()
    elif fetch_tile is False:
        fetch_tile = None
    minx, miny, maxx, maxy = case_bbox(case, journey, traces, radius_m)

    # Highest zoom at which the bbox fits inside the frame.
    z = _MAX_ZOOM
    while z > 1:
        x0, y1 = _merc(minx, miny, z)
        x1, y0 = _merc(maxx, maxy, z)
        if x1 - x0 <= W - 2 * PAD - 40 and y1 - y0 <= H - 2 * PAD - 40:
            break
        z -= 1
    cx, cy = _merc((minx + maxx) / 2, (miny + maxy) / 2, z)
    left, top = cx - W / 2, cy - H / 2  # global pixel coords of the image's top-left corner
    meters_per_px = 156_543.03392 * math.cos(math.radians((miny + maxy) / 2)) / 2**z

    def proj(lon: float, lat: float) -> tuple[float, float]:
        x, y = _merc(lon, lat, z)
        return x - left, y - top

    img = Image.new("RGB", (W, H), BG)
    have_basemap = False
    if fetch_tile is not None:
        n = 2**z
        for ty in range(int(top // TILE), int((top + H) // TILE) + 1):
            for tx in range(int(left // TILE), int((left + W) // TILE) + 1):
                if not 0 <= ty < n:
                    continue
                tile = fetch_tile(z, tx % n, ty)
                if tile is None:
                    continue
                img.paste(tile.resize((TILE, TILE)),
                          (round(tx * TILE - left), round(ty * TILE - top)))
                have_basemap = True
    d = ImageDraw.Draw(img, "RGBA")
    if have_basemap:
        d.rectangle([0, 0, W, H], fill=(255, 255, 255, 40))  # soften so overlays stand out
    else:
        for i in range(1, 6):
            x = PAD + i * (W - 2 * PAD) / 6
            y = PAD + i * (H - 2 * PAD) / 6
            d.line([(x, PAD), (x, H - PAD)], fill=(200, 205, 198, 255))
            d.line([(PAD, y), (W - PAD, y)], fill=(200, 205, 198, 255))
    d.rectangle([0, 0, W - 1, H - 1], outline=(150, 155, 150, 255))

    for p in case.permits:
        ring = [proj(*c) for c in circle_polygon(p.lon, p.lat, radius_m)]
        d.polygon(ring, fill=(46, 125, 50, 70), outline=(46, 125, 50, 255))
        x, y = proj(p.lon, p.lat)
        d.ellipse([x - 4, y - 4, x + 4, y + 4], fill=(46, 125, 50, 255))
    zone_px = [proj(*c) for c in zone_ring(case)]
    d.polygon(zone_px, fill=(211, 47, 47, 140), outline=(183, 28, 28, 255))
    zx = [p[0] for p in zone_px]
    zy = [p[1] for p in zone_px]
    zcx, zcy = (min(zx) + max(zx)) / 2, (min(zy) + max(zy)) / 2
    # Ring around the zone so a few-hectare cut is visible at county scale.
    zr = max(30.0, max(max(zx) - min(zx), max(zy) - min(zy)) / 2 + 12)
    d.ellipse([zcx - zr, zcy - zr, zcx + zr, zcy + zr], outline=(211, 47, 47, 255), width=3)

    legs = journey.legs if journey else []
    vids = [t.vehicle_id for t in traces] or [leg.vehicle_id for leg in legs]
    color_of = {v: _ROUTE_COLORS[i % len(_ROUTE_COLORS)]
                for i, v in enumerate(dict.fromkeys(vids))}
    for t in traces:
        if len(t.route) > 1:
            pts = [proj(q.lon, q.lat) for q in t.route]
            d.line(pts, fill=(255, 255, 255, 230), width=8)
            d.line(pts, fill=color_of[t.vehicle_id] + (255,), width=5)
        for g in t.gaps:
            d.line([proj(g.start.lon, g.start.lat), proj(g.end.lon, g.end.lat)],
                   fill=(211, 47, 47, 255), width=5)
    if not traces:
        for leg in legs:
            pts = [proj(q.lon, q.lat) for q in leg.path]
            d.line(pts, fill=(255, 255, 255, 230), width=8)
            d.line(pts, fill=color_of.get(leg.vehicle_id, (31, 94, 179)) + (255,), width=5)
    if journey:
        for st in journey.stops:
            x, y = proj(st.lon, st.lat)
            c = _STOP_COLORS.get(st.kind, (96, 125, 139))
            d.ellipse([x - 8, y - 8, x + 8, y + 8], fill=c + (255,),
                      outline=(255, 255, 255, 255), width=2)
        for b in journey.border_events:
            x, y = proj(b.lon, b.lat)
            d.polygon([(x, y - 12), (x + 11, y + 8), (x - 11, y + 8)],
                      fill=(211, 47, 47, 255), outline=(255, 255, 255, 255))

    def label(x: float, y: float, text: str) -> None:
        box = d.textbbox((x, y), text)
        d.rectangle([box[0] - 4, box[1] - 3, box[2] + 4, box[3] + 3],
                    fill=(255, 255, 255, 230), outline=(120, 120, 120, 255))
        d.text((x, y), text, fill=(30, 30, 30, 255))

    label(zcx + zr + 6, zcy - 6, f"Loss zone {case.area_ha:.1f} ha")
    if journey:
        for st in journey.stops:
            if st.kind == "deposit" and st.name:
                x, y = proj(st.lon, st.lat)
                label(x + 12, y - 6, st.name)
        for b in journey.border_events:
            x, y = proj(b.lon, b.lat)
            label(x + 14, y - 6, b.name)

    items = [("Loss zone", (211, 47, 47)), (f"Permit {radius_m:g} m circle", (46, 125, 50))]
    items += [(f"Route {v}", c) for v, c in color_of.items()]
    items += [("Stop: deposit", _STOP_COLORS["deposit"]), ("Stop: other", _STOP_COLORS["other"]),
              ("Border event", _STOP_COLORS["border"])]
    lx, ly = 16, 16
    d.rectangle([lx - 6, ly - 6, lx + 190, ly + 20 * len(items) + 2],
                fill=(255, 255, 255, 230), outline=(150, 155, 150, 255))
    for i, (text, c) in enumerate(items):
        d.rectangle([lx, ly + i * 20 + 3, lx + 12, ly + i * 20 + 15], fill=c + (255,))
        d.text((lx + 20, ly + i * 20 + 3), text, fill=(30, 30, 30, 255))

    km = 1.0 if meters_per_px * 120 < 5000 else 5.0
    bar = km * 1000 / meters_per_px
    bx, by = W - 24 - bar, H - 34
    d.rectangle([bx - 6, by - 18, bx + bar + 6, by + 8], fill=(255, 255, 255, 220))
    d.line([(bx, by), (bx + bar, by)], fill=(30, 30, 30, 255), width=3)
    d.text((bx, by - 15), f"{km:g} km", fill=(30, 30, 30, 255))
    foot = (f"{case.id}  bbox {minx:.4f},{miny:.4f} .. {maxx:.4f},{maxy:.4f} "
            f"(WGS84, Web Mercator z{z})")
    if have_basemap:
        foot += "  |  " + basemap_attribution()
    box = d.textbbox((8, H - 18), foot)
    d.rectangle([box[0] - 4, box[1] - 2, box[2] + 4, box[3] + 2], fill=(255, 255, 255, 220))
    d.text((8, H - 18), foot, fill=(60, 60, 60, 255))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def imagery_crops(run_dir: Path | None, case: CaseDetail,
                  margin: float = 0.002) -> tuple[dict[str, bytes], str | None]:
    """Crop before/after/delta overlays to the zone bbox (+ margin).

    Expects ``run_dir/overlays/{before,after,delta}.png`` plus ``bounds.json``
    (``{"west","south","east","north"}`` of the overlay images). Returns
    ({path: bytes}, reason_missing).
    """
    if run_dir is None:
        return {}, "no run data available (fixture source)"
    ov = Path(run_dir) / "overlays"
    if not ov.is_dir():
        return {}, "run has no overlays"
    try:
        b = json.loads((ov / "bounds.json").read_text("utf-8"))
        west, south, east, north = b["west"], b["south"], b["east"], b["north"]
    except (OSError, ValueError, KeyError):
        return {}, "overlays have no readable bounds.json"
    ring = zone_ring(case)
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    bx = (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)
    out: dict[str, bytes] = {}
    for name in ("before", "after", "delta"):
        f = ov / f"{name}.png"
        if not f.exists():
            continue
        with Image.open(f) as im:
            w, h = im.size
            left = max(0, int((bx[0] - west) / (east - west) * w))
            right = min(w, int((bx[2] - west) / (east - west) * w))
            top = max(0, int((north - bx[3]) / (north - south) * h))
            bottom = min(h, int((north - bx[1]) / (north - south) * h))
            if right <= left or bottom <= top:
                continue
            buf = io.BytesIO()
            im.convert("RGBA").crop((left, top, right, bottom)).save(buf, "PNG")
            out[f"imagery/{name}.png"] = buf.getvalue()
    if not out:
        return {}, "overlays present but none covers the zone"
    out["imagery/bounds.json"] = json.dumps(
        {"west": bx[0], "south": bx[1], "east": bx[2], "north": bx[3], "crs": "EPSG:4326"},
        indent=2).encode()
    return out, None

"""map.png (Pillow) and imagery crops."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC
from itertools import pairwise
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps
from shapely.geometry import LineString

from forestguard.api.schemas import CaseDetail, Journey, VehicleTrace

from .geo import circle_polygon
from .roads import Coordinate, RoadRouter

W, H = 1000, 700
_PLOT_HEIGHT = H - 58
_BG = (25, 27, 26)
_PANEL = (17, 19, 18, 240)
_TEXT = (228, 231, 226)
_AMBER = (255, 193, 88)
_TRACE = (195, 175, 139)
_RED = (255, 105, 91)
_PERMIT = (130, 210, 158)
# Route colours per truck, matching the /demo map: first truck amber, the truck the timber is
# reloaded onto after a hand-off in cyan. (glow, core, inner highlight)
_TRUCK_COLORS = [
    ((255, 154, 45), _AMBER, (255, 241, 208)),
    ((47, 168, 255), (127, 212, 255), (225, 245, 255)),
]
_ZONE_COLORS = {"illegal": _RED, "partial": (245, 163, 72), "legal": _PERMIT}
_SMALL_FONT = ImageFont.load_default(size=15)
_CREDIT_FONT = ImageFont.load_default(size=12)
_LABEL_FONT = ImageFont.load_default(size=18)
_TITLE_FONT = ImageFont.load_default(size=24)


def zone_ring(case: CaseDetail) -> list[tuple[float, float]]:
    geom = case.zone.geometry
    coords = geom.coordinates
    ring = coords[0] if geom.type == "Polygon" else coords[0][0]
    return [(c[0], c[1]) for c in ring]


def case_bbox(case: CaseDetail, journey: Journey | None,
              traces: list[VehicleTrace], radius_m: float,
              road_points: Iterable[Coordinate] = ()) -> tuple[float, float, float, float]:
    pts = list(zone_ring(case))
    pts.extend(road_points)
    for p in case.permits:
        pts.extend((c[0], c[1]) for c in circle_polygon(p.lon, p.lat, radius_m, 8))
    if journey:
        for leg in journey.legs:
            pts.extend((q.lon, q.lat) for q in leg.path)
        pts.extend((s.lon, s.lat) for s in journey.stops)
        pts.extend((b.lon, b.lat) for b in journey.border_events)
    for t in traces:
        pts.extend((q.lon, q.lat) for q in t.route)
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


# --- basemap ----------------------------------------------------------------
# Raster XYZ tiles drawn beneath the case geometry and cached by provider.
DEFAULT_BASEMAP_URL = "https://a.tile.opentopomap.org/{z}/{x}/{y}.png"
DEFAULT_ATTRIBUTION = (
    "OpenTopoMap (CC BY-SA) · © OpenStreetMap contributors, SRTM"
)
_TERRAIN_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
_TERRAIN_ATTRIBUTION = "Terrain: Mapzen / AWS (Copernicus EU-DEM)"
TILE = 256
_MAX_ZOOM = 16
_MAX_TERRAIN_ZOOM = 12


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
    return _tile_fetcher(url)


def _tile_fetcher(url: str) -> TileFetcher:
    key = hashlib.sha1(url.encode()).hexdigest()[:10]
    failed = False

    def fetch(z: int, x: int, y: int) -> Image.Image | None:
        nonlocal failed
        path = _cache_dir() / key / str(z) / str(x) / f"{y}.png"
        if path.exists():
            try:
                with Image.open(path) as cached:
                    return cached.convert("RGB")
            except OSError:
                pass
        if failed:  # one network failure -> stop trying for this render
            return None
        try:
            req = urllib.request.Request(url.format(z=z, x=x, y=y),
                                         headers={"User-Agent": "ForestGuard/0.1"})
            with urllib.request.urlopen(req, timeout=5) as r:
                data = r.read()
            with Image.open(io.BytesIO(data)) as response_image:
                im = response_image.convert("RGB")
        except (OSError, ValueError):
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


def _tile_mosaic(fetch: TileFetcher, z: int,
                 box: tuple[float, float, float, float]) -> Image.Image | None:
    left, top, right, bottom = map(round, box)
    x0, y0 = left // TILE, top // TILE
    x1, y1 = (right - 1) // TILE, (bottom - 1) // TILE
    mosaic = Image.new("RGBA", ((x1 - x0 + 1) * TILE, (y1 - y0 + 1) * TILE))
    n = 2**z
    for y in range(max(0, y0), min(n - 1, y1) + 1):
        for x in range(x0, x1 + 1):
            tile = fetch(z, x % n, y)
            if tile is not None:
                mosaic.paste(tile.resize((TILE, TILE)), ((x - x0) * TILE, (y - y0) * TILE))
    if mosaic.getbbox() is None:
        return None
    return mosaic.crop((left - x0 * TILE, top - y0 * TILE,
                        right - x0 * TILE, bottom - y0 * TILE))


def _map_background(basemap: TileFetcher | None, terrain: TileFetcher | None, z: int,
                    box: tuple[float, float, float, float],
                    meters_per_tile_pixel: float) -> tuple[Image.Image, list[str]]:
    size = (W, _PLOT_HEIGHT)
    tone = np.full((size[1], size[0]), 27.0, dtype=np.float32)
    credits = []
    if terrain is not None:
        terrain_zoom = min(z, _MAX_TERRAIN_ZOOM)
        factor = 2**(z - terrain_zoom)
        terrain_box = tuple(value / factor for value in box)
        dem = _tile_mosaic(terrain, terrain_zoom, terrain_box)
        if dem is not None:
            rgb = np.asarray(dem, dtype=np.float32)
            elevation = 256 * rgb[:, :, 0] + rgb[:, :, 1] + rgb[:, :, 2] / 256 - 32768
            south, east = np.gradient(elevation, meters_per_tile_pixel * factor)
            # Northwest light, with stronger relief so ridges read at report size.
            east *= 2.5
            south *= 2.5
            light = (0.63 + 0.55 * (east + south)) / np.sqrt(1 + east**2 + south**2)
            shaded = np.clip(9 + 81 * light, 8, 95).astype(np.uint8)
            # Ignore gradients across the edges of missing tiles.
            coverage = dem.getchannel("A").filter(ImageFilter.MinFilter(3))
            relief = Image.fromarray(shaded).resize(size, Image.Resampling.BILINEAR)
            mask = np.asarray(coverage.resize(size)) / 255
            tone += (np.asarray(relief, dtype=np.float32) - 27) * mask
            credits.append(_TERRAIN_ATTRIBUTION)
    if basemap is not None:
        tiles = _tile_mosaic(basemap, z, box)
        if tiles is not None:
            tiles = tiles.resize(size, Image.Resampling.BILINEAR)
            ink = np.asarray(ImageOps.grayscale(tiles), dtype=np.float32)
            # Dark linework and labels in the source become light on charcoal.
            tone += np.clip((235 - ink) * 0.40, -8, 80) * (
                np.asarray(tiles.getchannel("A")) / 255
            )
            credits.append(basemap_attribution())
    ground = Image.fromarray(np.clip(tone, 0, 175).astype(np.uint8)).convert("RGB")
    if not credits:
        grid = ImageDraw.Draw(ground)
        for x in range(100, W, 100):
            grid.line((x, 0, x, size[1]), fill=(42, 45, 43))
        for y in range(100, size[1], 100):
            grid.line((0, y, W, y), fill=(42, 45, 43))
    return ground, credits


def _route_distance(coords: list[tuple[float, float]]) -> float:
    distance = 0.0
    for (lon0, lat0), (lon1, lat1) in pairwise(coords):
        d_lat = math.radians(lat1 - lat0)
        d_lon = math.radians(lon1 - lon0)
        a = (math.sin(d_lat / 2)**2 + math.cos(math.radians(lat0))
             * math.cos(math.radians(lat1)) * math.sin(d_lon / 2)**2)
        distance += 12742 * math.asin(min(1.0, math.sqrt(a)))
    return distance


def _case_card(draw: ImageDraw.ImageDraw, case: CaseDetail,
               zone: tuple[float, float], color: tuple[int, int, int]) -> tuple[int, int, int, int]:
    cx, cy = zone
    width, height = 193, 180
    x = round(cx) + 24
    if x + width > W - 16:
        x = round(cx) - width - 24
    x = max(16, x)
    y = min(max(16, round(cy) - height + 22), _PLOT_HEIGHT - height - 16)
    box = (x, y, x + width, y + height)
    draw.line((cx, cy, x if x > cx else x + width, y + height - 22),
              fill=(*color, 190), width=2)
    draw.rounded_rectangle(box, 8, fill=_PANEL, outline=(*color, 160))
    draw.rectangle((x, y + 10, x + 4, y + height - 10), fill=color)
    draw.text((x + 14, y + 12), f"{case.classification.upper()} CUT",
              font=_LABEL_FONT, fill=color, stroke_width=1)
    draw.text((x + 14, y + 39), f"Severity {case.severity}",
              font=_TITLE_FONT, fill=_TEXT)
    for i, (label, value) in enumerate((
        ("AREA", f"{case.area_ha:.1f} ha"),
        ("TRUCKS", str(case.vehicles)),
        ("DATE", case.detected_at.astimezone(UTC).strftime("%d %b %Y")),
        ("CASE", case.id.removeprefix("CASE-")),
    )):
        ly = y + 81 + 22 * i
        draw.text((x + 14, ly), label, font=_SMALL_FONT, fill=(164, 172, 166))
        if draw.textlength(value, font=_SMALL_FONT) > width - 98:
            while draw.textlength(value + "…", font=_SMALL_FONT) > width - 98:
                value = value[:-1]
            value += "…"
        draw.text((x + 84, ly), value, font=_SMALL_FONT, fill=_TEXT)
    return box


def render_map(case: CaseDetail, journey: Journey | None, traces: list[VehicleTrace],
               radius_m: float, fetch_tile: TileFetcher | bool | None = True, *,
               route_on_roads: RoadRouter | None = None) -> bytes:
    """Render the case with terrain, a highlighted route, and a static map key.

    With the default tile provider, use OpenTopoMap context and hillshaded elevation.
    Explicit tile fetchers supply raster context only. False or None is fully offline.
    """
    basemap = fetch_tile if callable(fetch_tile) else None
    if fetch_tile is True:
        basemap = basemap_fetcher()
    terrain = _tile_fetcher(_TERRAIN_URL) if fetch_tile is True and basemap is not None else None
    legs = journey.legs if journey else []
    routes = [[(p.lon, p.lat) for p in leg.path] for leg in legs if len(leg.path) > 1]
    route_vehicles = [leg.vehicle_id for leg in legs if len(leg.path) > 1]
    routed = set(route_vehicles)
    for trace in traces:
        if trace.vehicle_id not in routed and len(trace.route) > 1:
            routes.append([(p.lon, p.lat) for p in trace.route])
            route_vehicles.append(trace.vehicle_id)
    truck_order = list(dict.fromkeys(route_vehicles))
    route_colors = [_TRUCK_COLORS[min(truck_order.index(v), len(_TRUCK_COLORS) - 1)]
                    for v in route_vehicles]
    road_routes = [route_on_roads(line[0], line[-1]) if route_on_roads else None for line in routes]
    road_points = (point for route in road_routes if route is not None for point in route.points)
    minx, miny, maxx, maxy = case_bbox(case, journey, traces, radius_m, road_points)

    # Fit the plotted data with room for labels. Use fractional zoom between tile levels.
    z = _MAX_ZOOM
    while True:
        x0, y1 = _merc(minx, miny, z)
        x1, y0 = _merc(maxx, maxy, z)
        dx, dy = x1 - x0, y1 - y0
        if z == 1 or (dx <= W - 144 and dy <= _PLOT_HEIGHT - 144):
            break
        z -= 1
    scale = min(1.8, (W - 144) / max(1, dx), (_PLOT_HEIGHT - 144) / max(1, dy))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    left, top = cx - W / (2 * scale), cy - _PLOT_HEIGHT / (2 * scale)
    box = (left, top, left + W / scale, top + _PLOT_HEIGHT / scale)
    meters_per_tile_pixel = 156_543.03392 * math.cos(math.radians((miny + maxy) / 2)) / 2**z

    def project(lon: float, lat: float) -> tuple[float, float]:
        x, y = _merc(lon, lat, z)
        return (x - left) * scale, (y - top) * scale

    ground, credits = _map_background(basemap, terrain, z, box, meters_per_tile_pixel)
    img = Image.new("RGB", (W, H), _BG)
    img.paste(ground)
    draw = ImageDraw.Draw(img, "RGBA")
    zone_color = _ZONE_COLORS[case.classification]
    for permit in case.permits:
        ring = [project(*p) for p in circle_polygon(permit.lon, permit.lat, radius_m)]
        draw.polygon(ring, fill=(*_PERMIT, 60), outline=_PERMIT, width=2)
        x, y = project(permit.lon, permit.lat)
        draw.ellipse((x - 4, y - 4, x + 4, y + 4), fill=_PERMIT)

    zone = [project(*p) for p in zone_ring(case)]
    center = project(*case.centroid)
    zone_radius = max(math.dist(center, p) for p in zone)
    draw.polygon(zone, fill=(*zone_color, 100), outline=zone_color, width=2)
    if zone_radius < 13:
        x, y = center
        draw.ellipse((x - 13, y - 13, x + 13, y + 13), outline=zone_color, width=2)

    projected_routes = [
        [project(*p) for p in (road.points if road else recorded)]
        for recorded, road in zip(routes, road_routes, strict=True)
    ]

    pins: list[tuple[float, float, str]] = []
    if journey is not None:
        stops = [(event.lon, event.lat, event.name) for event in journey.border_events]
        stops.extend((stop.lon, stop.lat, stop.name or stop.kind.capitalize())
                     for stop in journey.stops if stop.kind in ("deposit", "border"))
        for lon, lat, name in stops:
            x, y = project(lon, lat)
            if all(math.hypot(x - px, y - py) > 14 for px, py, _ in pins):
                pins.append((x, y, name))

    for i, (glow_color, _, _) in enumerate(_TRUCK_COLORS):
        glow = Image.new("L", img.size)
        glow_draw = ImageDraw.Draw(glow)
        for line, road, colors in zip(projected_routes, road_routes, route_colors, strict=True):
            if road and colors is _TRUCK_COLORS[i]:
                glow_draw.line(line, fill=155, width=13, joint="curve")
        if i == 0:
            for x, y, _ in pins:
                glow_draw.ellipse((x - 15, y - 15, x + 15, y + 15), fill=190)
        img.paste(glow_color, mask=glow.filter(ImageFilter.GaussianBlur(8)))

    drawn = zip(projected_routes, road_routes, route_colors, strict=True)
    for line, road, (_, core, inner) in drawn:
        if road:
            draw.line(line, fill=core, width=5, joint="curve")
            draw.line(line, fill=inner, width=2, joint="curve")
        else:
            draw.line(line, fill=_TRACE, width=3, joint="curve")
    for trace in traces:
        for gap in trace.gaps:
            draw.line((project(gap.start.lon, gap.start.lat), project(gap.end.lon, gap.end.lat)),
                      fill=_RED, width=5)
    if zone_radius < 13:
        x, y = center
        draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=zone_color)
    for x, y, _ in pins:
        draw.ellipse((x - 8, y - 8, x + 8, y + 8), fill=(255, 242, 210),
                     outline=_AMBER, width=2)
    occupied = [_case_card(draw, case, center, zone_color)]
    occupied.extend((x - 11, y - 11, x + 11, y + 11) for x, y, _ in pins)

    def place_label(x: float, y: float, label: str, distance: bool = False) -> None:
        font = _SMALL_FONT if distance else _LABEL_FONT
        width = draw.textlength(label, font=font) + 20
        height = 28 if distance else 31
        for lx, ly in ((x - width / 2, y - height - 13), (x + 13, y - height / 2),
                       (x - width - 13, y - height / 2), (x - width / 2, y + 13)):
            if lx < 10 or ly < 10 or lx + width > W - 10 or ly + height > _PLOT_HEIGHT - 10:
                continue
            candidate = (lx, ly, lx + width, ly + height)
            if any(lx < bx1 and lx + width > bx0 and ly < by1 and ly + height > by0
                   for bx0, by0, bx1, by1 in occupied):
                continue
            draw.rounded_rectangle(candidate, height / 2 if distance else 7,
                                   fill=_PANEL, outline=(*_AMBER, 95))
            draw.text((lx + width / 2, ly + height / 2), label, font=font, anchor="mm",
                      fill=(255, 222, 160))
            occupied.append(candidate)
            break

    for x, y, name in pins:
        place_label(x, y, name)
    for recorded, line, road in zip(routes, projected_routes, road_routes, strict=True):
        dist = road.distance_km if road else _route_distance(recorded)
        if dist >= 0.1:
            midpoint = LineString(line).interpolate(0.5, normalized=True)
            unit = "km by road" if road else "km"
            place_label(midpoint.x, midpoint.y, f"{dist:.1f} {unit}", True)

    draw.line((0, _PLOT_HEIGHT, W, _PLOT_HEIGHT), fill=(65, 69, 65))
    legend = [("Loss area", zone_color)]
    if any(road_routes):
        pairs = zip(route_vehicles, road_routes, strict=True)
        road_trucks = list(dict.fromkeys(v for v, r in pairs if r))
        if len(road_trucks) > 1:
            for v in road_trucks[:len(_TRUCK_COLORS)]:
                color = _TRUCK_COLORS[min(truck_order.index(v), len(_TRUCK_COLORS) - 1)][1]
                legend.append((f"Road route, {v}", color))
        else:
            legend.append(("Estimated road route", _AMBER))
        credits.append("OSRM / © OpenStreetMap contributors · osm.org/fixthemap")
    if any(road is None for road in road_routes):
        legend.append(("Recorded path", _TRACE))
    if pins:
        legend.append(("Deposit / border", (255, 242, 210)))
    if case.permits:
        legend.append(("Permit area", _PERMIT))
    if any(trace.gaps for trace in traces):
        legend.append(("Tachograph gap", _RED))
    x, y = 18, _PLOT_HEIGHT + 15
    for label, color in legend:
        draw.rounded_rectangle((x, y - 4, x + 15, y + 4), 2, fill=color)
        draw.text((x + 23, y), label, anchor="lm", font=_SMALL_FONT, fill=_TEXT)
        x += round(draw.textlength(label, font=_SMALL_FONT)) + 48
    draw.text((18, H - 16), "   |   ".join(credits), anchor="lm",
              font=_CREDIT_FONT, fill=(167, 175, 170))

    meters_per_pixel = meters_per_tile_pixel / scale
    target = meters_per_pixel * 115
    power = 10**math.floor(math.log10(target))
    meters = max(step * power for step in (0.5, 1, 2, 5) if step * power <= target)
    length = meters / meters_per_pixel
    bx, by = W - 19, _PLOT_HEIGHT - 19
    scale_label = f"{meters / 1000:g} km" if meters >= 1000 else f"{meters:g} m"
    label_x = bx - length - 9
    label_width = draw.textlength(scale_label, font=_SMALL_FONT)
    draw.rounded_rectangle((label_x - label_width - 8, by - 12, bx + 7, by + 12),
                           5, fill=_PANEL)
    draw.line((bx - length, by, bx, by), fill=_TEXT, width=2)
    for sx in (bx - length, bx):
        draw.line((sx, by - 4, sx, by + 3), fill=_TEXT, width=2)
    draw.text((label_x, by), scale_label, anchor="rm", font=_SMALL_FONT, fill=_TEXT)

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

"""map.png (Pillow) and imagery crops."""

from __future__ import annotations

import io
import json
import math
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


def render_map(case: CaseDetail, journey: Journey | None, traces: list[VehicleTrace],
               radius_m: float) -> bytes:
    minx, miny, maxx, maxy = case_bbox(case, journey, traces, radius_m)
    minx, maxx = minx - 0.01, maxx + 0.01
    miny, maxy = miny - 0.01, maxy + 0.01
    kx = math.cos(math.radians((miny + maxy) / 2))  # equirectangular: x scaled by cos(lat)
    s = min((W - 2 * PAD) / ((maxx - minx) * kx), (H - 2 * PAD) / (maxy - miny))
    ox = (W - (maxx - minx) * kx * s) / 2
    oy = (H - (maxy - miny) * s) / 2

    def proj(lon: float, lat: float) -> tuple[float, float]:
        return ox + (lon - minx) * kx * s, H - oy - (lat - miny) * s

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img, "RGBA")
    for i in range(1, 6):
        x = PAD + i * (W - 2 * PAD) / 6
        y = PAD + i * (H - 2 * PAD) / 6
        d.line([(x, PAD), (x, H - PAD)], fill=(200, 205, 198, 255))
        d.line([(PAD, y), (W - PAD, y)], fill=(200, 205, 198, 255))
    d.rectangle([PAD, PAD, W - PAD, H - PAD], outline=(150, 155, 150, 255))

    for p in case.permits:
        ring = [proj(*c) for c in circle_polygon(p.lon, p.lat, radius_m)]
        d.polygon(ring, fill=(46, 125, 50, 70), outline=(46, 125, 50, 255))
        x, y = proj(p.lon, p.lat)
        d.ellipse([x - 4, y - 4, x + 4, y + 4], fill=(46, 125, 50, 255))
    d.polygon([proj(*c) for c in zone_ring(case)], fill=(211, 47, 47, 120),
              outline=(183, 28, 28, 255))

    legs = journey.legs if journey else []
    vids = [t.vehicle_id for t in traces] or [leg.vehicle_id for leg in legs]
    color_of = {v: _ROUTE_COLORS[i % len(_ROUTE_COLORS)] for i, v in enumerate(dict.fromkeys(vids))}
    for t in traces:
        if len(t.route) > 1:
            d.line([proj(q.lon, q.lat) for q in t.route], fill=color_of[t.vehicle_id] + (255,),
                   width=4)
        for g in t.gaps:
            d.line([proj(g.start.lon, g.start.lat), proj(g.end.lon, g.end.lat)],
                   fill=(211, 47, 47, 255), width=4)
    if not traces:
        for leg in legs:
            d.line([proj(q.lon, q.lat) for q in leg.path],
                   fill=color_of.get(leg.vehicle_id, (31, 94, 179)) + (255,), width=4)
    if journey:
        for st in journey.stops:
            x, y = proj(st.lon, st.lat)
            c = _STOP_COLORS.get(st.kind, (96, 125, 139))
            d.ellipse([x - 7, y - 7, x + 7, y + 7], fill=c + (255,), outline=(255, 255, 255, 255))
        for b in journey.border_events:
            x, y = proj(b.lon, b.lat)
            d.polygon([(x, y - 10), (x + 9, y + 7), (x - 9, y + 7)], fill=(211, 47, 47, 255),
                      outline=(255, 255, 255, 255))

    items = [("Loss zone", (211, 47, 47)), (f"Permit {radius_m:g} m circle", (46, 125, 50))]
    items += [(f"Route {v}", c) for v, c in color_of.items()]
    items += [("Stop: deposit", _STOP_COLORS["deposit"]), ("Stop: other", _STOP_COLORS["other"]),
              ("Border event", _STOP_COLORS["border"])]
    lx, ly = PAD + 10, PAD + 10
    d.rectangle([lx - 6, ly - 6, lx + 190, ly + 20 * len(items) + 2],
                fill=(255, 255, 255, 220), outline=(150, 155, 150, 255))
    for i, (label, c) in enumerate(items):
        d.rectangle([lx, ly + i * 20 + 3, lx + 12, ly + i * 20 + 15], fill=c + (255,))
        d.text((lx + 20, ly + i * 20 + 3), label, fill=(30, 30, 30, 255))
    km_px = (1000 / 111_320) * s
    bx, by = W - PAD - 20 - km_px, H - PAD - 20
    d.line([(bx, by), (bx + km_px, by)], fill=(30, 30, 30, 255), width=3)
    d.text((bx, by - 14), "1 km", fill=(30, 30, 30, 255))
    d.text((PAD, H - PAD + 8),
           f"{case.id}  bbox {minx:.4f},{miny:.4f} .. {maxx:.4f},{maxy:.4f} "
           "(WGS84, equirectangular)", fill=(60, 60, 60, 255))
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

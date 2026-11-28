"""Geocoding proxy: ``GET /geo/comune?q=`` -> Romanian places (Nominatim), cached and throttled."""

from __future__ import annotations

import threading
import time
from collections import OrderedDict

import httpx
from fastapi import APIRouter, HTTPException, Query

from forestguard.api.schemas import ComuneHit

router = APIRouter(prefix="/geo", tags=["geo"])

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "ForestGuard/0.1"
TIMEOUT_S = 8.0
MIN_INTERVAL_S = 1.0  # Nominatim usage policy: at most 1 request/s
CACHE_SIZE = 256
PLACES = {"village", "hamlet", "commune", "municipality", "town", "city", "suburb", "locality"}

_cache: OrderedDict[tuple[str, int], list[dict]] = OrderedDict()
_lock = threading.Lock()
_last_call = 0.0


def _fetch(q: str, limit: int) -> list[dict]:
    """One upstream call, spaced >= 1 s from the previous one."""
    global _last_call
    with _lock:
        wait = _last_call + MIN_INTERVAL_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            r = httpx.get(
                NOMINATIM_URL,
                params={
                    "q": q,
                    "countrycodes": "ro",
                    "format": "jsonv2",
                    "addressdetails": 1,
                    "limit": min(max(limit * 3, 10), 40),  # filtered below
                    "accept-language": "ro",
                },
                headers={"User-Agent": USER_AGENT},
                timeout=TIMEOUT_S,
            )
            r.raise_for_status()
            data = r.json()
        finally:
            _last_call = time.monotonic()
    if not isinstance(data, list):
        raise ValueError("unexpected Nominatim response")
    return data


def _admin(hit: dict) -> bool:
    """Village / commune / town / city, or an administrative boundary at commune level or finer."""
    if hit.get("addresstype") in PLACES or hit.get("type") in PLACES:
        return True
    if hit.get("category") == "boundary" and hit.get("type") == "administrative":
        try:
            return int(hit.get("admin_level", 0)) >= 8  # OSM: 8 = commune, 9+ = villages
        except (TypeError, ValueError):
            return False
    return False


def _hit(h: dict) -> ComuneHit | None:
    try:
        lon, lat = float(h["lon"]), float(h["lat"])
    except (KeyError, TypeError, ValueError):
        return None
    addr = h.get("address") or {}
    name = h.get("name") or h.get("display_name", "").split(",")[0]
    county = addr.get("county") or addr.get("state")
    bbox = None
    if h.get("boundingbox"):  # Nominatim order: [south, north, west, east]
        s, n, w, e = (float(v) for v in h["boundingbox"])
        bbox = [w, s, e, n]
    return ComuneHit(
        name=name,
        county=county,
        label=f"{name}, {county}" if county else name,
        lon=lon,
        lat=lat,
        bbox=bbox,
    )


@router.get("/comune", response_model=list[ComuneHit])
def comune(q: str = "", limit: int = Query(8, ge=1, le=20)) -> list[ComuneHit]:
    q = q.strip()
    if len(q) < 2:
        return []
    key = (q.casefold(), limit)
    if key in _cache:
        _cache.move_to_end(key)
        raw = _cache[key]
    else:
        try:
            raw = _fetch(q, limit)
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(502, f"geocoder unavailable: {type(e).__name__}") from e
        _cache[key] = raw
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    out: list[ComuneHit] = []
    for h in raw:
        if not _admin(h) or (hit := _hit(h)) is None:
            continue
        if any(o.label == hit.label and abs(o.lon - hit.lon) < 0.02 for o in out):
            continue
        out.append(hit)
        if len(out) >= limit:
            break
    return out

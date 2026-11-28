"""OpenStreetMap road routes for the static case map."""

from __future__ import annotations

import json
import math
import os
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError
from urllib.parse import urlsplit

_DEMO_URL = "https://router.project-osrm.org/route/v1/driving"
_DEMO_HOSTS = {"router.project-osrm.org", "routing.openstreetmap.de"}
_demo_lock = Lock()
_last_demo_request = 0.0

type Coordinate = tuple[float, float]


@dataclass(frozen=True)
class RoadRoute:
    points: tuple[Coordinate, ...]
    distance_km: float


type RoadRouter = Callable[[Coordinate, Coordinate], RoadRoute | None]


@lru_cache(maxsize=256)
def _lookup(endpoint: str, start: Coordinate, end: Coordinate) -> RoadRoute | None:
    global _last_demo_request
    coordinates = ";".join(f"{lon:.6f},{lat:.6f}" for lon, lat in (start, end))
    request = urllib.request.Request(
        f"{endpoint}/{coordinates}?overview=full&geometries=geojson&generate_hints=false",
        headers={"User-Agent": "ForestGuard/0.1"},
    )
    if urlsplit(endpoint).hostname in _DEMO_HOSTS:
        with _demo_lock:
            sleep(max(0, 1 - (monotonic() - _last_demo_request)))
            _last_demo_request = monotonic()
    with urllib.request.urlopen(request, timeout=4) as response:
        result = json.loads(response.read(2_000_000))
    if result["code"] != "Ok":
        return None
    route = result["routes"][0]
    points = tuple((float(lon), float(lat)) for lon, lat in route["geometry"]["coordinates"])
    distance_km = float(route["distance"]) / 1000
    if len(points) < 2 or not (math.isfinite(distance_km) and distance_km > 0):
        return None
    if not all(-180 <= lon <= 180 and -90 <= lat <= 90 for lon, lat in points):
        return None
    return RoadRoute(points, distance_km)


def road_router(synthetic: bool) -> RoadRouter | None:
    """Use the detector's demo router for synthetic trips or a configured OSRM endpoint."""
    endpoint = os.environ.get("FORESTGUARD_OSRM_URL", _DEMO_URL if synthetic else "").strip()
    if not endpoint or endpoint.lower() == "off":
        return None
    endpoint = endpoint.rstrip("/")
    unavailable = False

    def lookup(start: Coordinate, end: Coordinate) -> RoadRoute | None:
        nonlocal unavailable
        if unavailable or start == end:
            return None
        try:
            return _lookup(endpoint, start, end)
        except HTTPError as exc:
            # OSRM returns HTTP 400 when an individual coordinate pair can't be routed.
            exc.close()
            unavailable = exc.code != 400
        except (OSError, ValueError, TypeError, KeyError, IndexError):
            unavailable = True
        return None

    return lookup

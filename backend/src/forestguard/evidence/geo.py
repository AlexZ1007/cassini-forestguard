"""Model -> GeoJSON / CSV converters."""

from __future__ import annotations

import csv
import io
import math
from typing import Any

from forestguard.api.schemas import (
    CaseDetail,
    Feature,
    FeatureCollection,
    Geometry,
    Journey,
    VehicleTrace,
)

_M_PER_DEG_LAT = 111_320.0


def circle_polygon(lon: float, lat: float, radius_m: float, n: int = 64) -> list[list[float]]:
    """Closed ring approximating a circle of ``radius_m`` metres around (lon, lat).

    Approximation: a local equirectangular metres->degrees conversion (1 deg lat = 111.32 km,
    1 deg lon scaled by cos(lat)). Error is well under 1 m for a 100 m radius.
    """
    dlat = radius_m / _M_PER_DEG_LAT
    dlon = radius_m / (_M_PER_DEG_LAT * math.cos(math.radians(lat)))
    ring = [
        [round(lon + dlon * math.cos(2 * math.pi * i / n), 7),
         round(lat + dlat * math.sin(2 * math.pi * i / n), 7)]
        for i in range(n)
    ]
    ring.append(ring[0])
    return ring


def _fc(features: list[Feature]) -> dict[str, Any]:
    return FeatureCollection(features=features).model_dump(mode="json")


def _pt(lon: float, lat: float) -> Geometry:
    return Geometry(type="Point", coordinates=[lon, lat])


def zone_geojson(case: CaseDetail) -> dict[str, Any]:
    zone = case.zone.model_copy(deep=True)
    zone.properties = {**zone.properties, "case_id": case.id, "coverage": case.coverage,
                       "method": case.method}
    return _fc([zone])


def permits_geojson(case: CaseDetail, radius_m: float) -> dict[str, Any]:
    feats: list[Feature] = []
    for p in case.permits:
        props = {"permit_id": p.permit_id, "emitted_at": p.emitted_at.isoformat(),
                 "volume_m3": p.volume_m3}
        feats.append(Feature(id=p.permit_id, geometry=_pt(p.lon, p.lat),
                             properties={**props, "kind": "permit"}))
        feats.append(Feature(
            id=f"{p.permit_id}:circle",
            geometry=Geometry(type="Polygon",
                              coordinates=[circle_polygon(p.lon, p.lat, radius_m)]),
            properties={**props, "kind": "permit_circle", "radius_m": radius_m}))
    return _fc(feats)


def journey_geojson(journey: Journey) -> dict[str, Any]:
    feats: list[Feature] = []
    for i, leg in enumerate(journey.legs):
        feats.append(Feature(
            id=f"leg-{i + 1}",
            geometry=Geometry(type="LineString",
                              coordinates=[[p.lon, p.lat] for p in leg.path]),
            properties={
                "kind": "leg", "vehicle_id": leg.vehicle_id, "from_node": leg.from_node,
                "to_node": leg.to_node, "dep_ts": leg.dep_ts.isoformat(),
                "arr_ts": leg.arr_ts.isoformat(), "confidence": leg.confidence,
                "ts": [p.ts.isoformat() for p in leg.path],
            }))
    for s in journey.stops:
        feats.append(Feature(
            id=s.id, geometry=_pt(s.lon, s.lat),
            properties={"kind": "stop", "stop_kind": s.kind, "name": s.name,
                        "vehicle_id": s.vehicle_id, "arrival": s.arrival.isoformat(),
                        "departure": s.departure.isoformat() if s.departure else None}))
    # hand-offs are placed at the receiving vehicle's deposit stop when one exists
    for i, h in enumerate(journey.handoffs):
        loc = next((s for s in journey.stops
                    if s.kind == "deposit" and s.vehicle_id == h.to_vehicle), None)
        geom = _pt(loc.lon, loc.lat) if loc else None
        if geom is None:
            continue
        feats.append(Feature(
            id=f"handoff-{i + 1}", geometry=geom,
            properties={"kind": "handoff", "deposit_id": h.deposit_id,
                        "from_vehicle": h.from_vehicle, "to_vehicle": h.to_vehicle,
                        "ts": h.ts.isoformat(), "score": h.score}))
    for i, b in enumerate(journey.border_events):
        feats.append(Feature(
            id=f"border-{i + 1}", geometry=_pt(b.lon, b.lat),
            properties={"kind": "border_event", "name": b.name, "vehicle_id": b.vehicle_id,
                        "ts": b.ts.isoformat()}))
    return _fc(feats)


def _csv(header: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def tachograph_csv(t: VehicleTrace) -> bytes:
    return _csv(["ts", "lon", "lat"], [[p.ts.isoformat(), p.lon, p.lat] for p in t.route])


def toll_csv(t: VehicleTrace) -> bytes:
    return _csv(["gantry_id", "ts", "lon", "lat", "matched"],
                [[x.gantry_id, x.ts.isoformat(), x.lon, x.lat, str(x.matched).lower()]
                 for x in t.toll_passages])


def gaps_csv(t: VehicleTrace) -> bytes:
    return _csv(
        ["start_ts", "start_lon", "start_lat", "end_ts", "end_lon", "end_lat", "minutes"],
        [[g.start.ts.isoformat(), g.start.lon, g.start.lat, g.end.ts.isoformat(), g.end.lon,
          g.end.lat, round((g.end.ts - g.start.ts).total_seconds() / 60)] for g in t.gaps])


def stops_csv(t: VehicleTrace) -> bytes:
    return _csv(
        ["id", "kind", "name", "lon", "lat", "arrival", "departure"],
        [[s.id, s.kind, s.name or "", s.lon, s.lat, s.arrival.isoformat(),
          s.departure.isoformat() if s.departure else ""] for s in t.stops])

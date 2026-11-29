"""Build the evidence zip for a case, in memory and deterministically."""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from datetime import UTC, datetime
from typing import Any

from forestguard.api.schemas import VehicleTrace
from forestguard.config import Settings, get_settings

from . import geo, render, report
from .roads import road_router
from .sources import EvidenceSource, default_source

_ZIP_DATE = (1980, 1, 1, 0, 0, 0)


class CaseNotFound(LookupError):
    pass


def _json(obj: Any) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=False) + "\n").encode("utf-8")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack_filename(case_id: str, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    return f"forestguard-case-{case_id}-{now.strftime('%Y%m%d')}.zip"


def build_report_pdf(case_id: str, source: EvidenceSource | None = None,
                     cfg: Settings | None = None, now: datetime | None = None) -> bytes:
    """Return just the case report PDF (same content as ``report.pdf`` in the pack)."""
    source = source or default_source()
    cfg = cfg or get_settings()
    now = now or datetime.now(UTC)
    case = source.case(case_id)
    if case is None:
        raise CaseNotFound(case_id)
    journey = source.journey(case_id)
    traces = [t for v in case.vehicle_list if (t := source.vehicle_trace(v.vehicle_id)) is not None]
    radius = cfg.stage2.PERMIT_RADIUS_M
    imagery, _ = render.imagery_crops(source.run_dir(), case)
    map_png = render.render_map(case, journey, traces, radius,
                                route_on_roads=road_router(source.synthetic))
    return report.build_report(case, journey, traces, cfg, map_png, imagery, now, source.synthetic)


def build_evidence_pack(case_id: str, source: EvidenceSource | None = None,
                        cfg: Settings | None = None, now: datetime | None = None) -> bytes:
    """Return the zip bytes. Raises ``CaseNotFound`` for an unknown case.

    File order and zip timestamps are fixed. The generated stamp and available map tiles
    and road routes can change between exports.
    """
    source = source or default_source()
    cfg = cfg or get_settings()
    now = now or datetime.now(UTC)

    case = source.case(case_id)
    if case is None:
        raise CaseNotFound(case_id)
    missing: list[dict[str, str]] = []

    journey = source.journey(case_id)
    if journey is None:
        missing.append({"item": "journey", "reason": "no journey reconstructed for this case"})

    traces: list[VehicleTrace] = []
    for v in case.vehicle_list:
        t = source.vehicle_trace(v.vehicle_id)
        if t is None:
            missing.append({"item": f"vehicles/{v.vehicle_id}",
                            "reason": "no vehicle trace available"})
        else:
            traces.append(t)

    radius = cfg.stage2.PERMIT_RADIUS_M
    files: dict[str, bytes] = {
        "case.json": _json(case.model_dump(mode="json")),
        "score_breakdown.json": _json({
            "case_id": case.id,
            "severity": case.severity,
            "factors": case.score_breakdown,
            "formula": "severity = sum over factors of weight * normalised factor value, "
                       "scaled to 0-100; the 'total' entry is the sum of the factor points.",
            "weights": cfg.stage5.severity_weights.model_dump(),
        }),
        "zone.geojson": _json(geo.zone_geojson(case)),
        "permits.geojson": _json(geo.permits_geojson(case, radius)),
    }
    if journey is not None:
        files["journey.geojson"] = _json(geo.journey_geojson(journey))
    for t in traces:
        base = f"vehicles/{t.vehicle_id}/"
        files[base + "tachograph.csv"] = geo.tachograph_csv(t)
        files[base + "toll_passages.csv"] = geo.toll_csv(t)
        files[base + "gaps.csv"] = geo.gaps_csv(t)
        files[base + "stops.csv"] = geo.stops_csv(t)

    imagery, reason = render.imagery_crops(source.run_dir(), case)
    if reason:
        missing.append({"item": "imagery", "reason": reason})
    files.update(imagery)

    snapshot = source.config_snapshot()
    if snapshot is None:
        missing.append({"item": "config_snapshot", "reason": "no run manifest available"})

    map_png = render.render_map(case, journey, traces, radius,
                                route_on_roads=road_router(source.synthetic))
    files["map.png"] = map_png

    pdf = report.build_report(case, journey, traces, cfg, map_png, imagery, now, source.synthetic)
    files["report.pdf"] = pdf

    manifest = {
        "case_id": case.id,
        "run_id": source.run_id,
        "generated_at": now.astimezone(UTC).isoformat(),
        "generator": report.GENERATOR_VERSION,
        "synthetic_vehicle_data": source.synthetic,
        "config_snapshot": snapshot,
        "files": [{"path": n, "sha256": sha256(files[n]), "bytes": len(files[n])}
                  for n in sorted(files)],
        "missing": missing,
        "note": "manifest.json is not hashed (a file cannot contain its own hash).",
    }
    files["manifest.json"] = _json(manifest)

    root = f"forestguard-case-{case.id}/"
    order = ["report.pdf", "manifest.json"] + sorted(
        n for n in files if n not in ("report.pdf", "manifest.json"))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in order:
            info = zipfile.ZipInfo(root + name, date_time=_ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name])
    return buf.getvalue()

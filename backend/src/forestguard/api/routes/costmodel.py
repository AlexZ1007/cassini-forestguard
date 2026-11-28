"""Cost model endpoints: model registry and P10/P50/P90 prediction for a polygon."""

from __future__ import annotations

import json
import math

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from forestguard.api.schemas import (
    CostBatchItem,
    CostBatchPrediction,
    CostBatchRequest,
    CostModelDetail,
    CostModelSummary,
    CostPrediction,
    CostPredictRequest,
    ScanItem,
    ScanRequest,
    ScanResponse,
)
from forestguard.costmodel import TASKS, inference, registry
from forestguard.costmodel import config as cmconfig

router = APIRouter(prefix="/costmodel", tags=["costmodel"])

_ERRORS = (inference.InferenceError, inference.NoActiveModel, inference.DemUnavailable)


def _clean(d: dict) -> dict:
    """NaN is not valid JSON: report missing terrain values as null."""
    return {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in d.items()}


def _tasks(requested: list[str] | None) -> list[str]:
    return list(requested) if requested else list(TASKS)


def _score(geometry: dict, stand, tasks: list[str], cfg, cd) -> CostPrediction:
    geom = inference.parse_geometry(geometry)
    terrain = inference.terrain_for(geom, cd, cfg)
    row = inference.build_row(terrain, stand.model_dump() if stand else None)
    preds = inference.predict_row(row, terrain, tasks, cfg.models_dir)
    return CostPrediction.model_validate(
        {
            "predictions": preds,
            "terrain": _clean(terrain["features"]),
            "area_ha": terrain["area_ha"],
            "dem_version": terrain["dem_version"],
        }
    )


def _http(e: Exception) -> HTTPException:
    if isinstance(e, inference.NoActiveModel):
        return HTTPException(503, str(e))
    if isinstance(e, inference.DemUnavailable):
        return HTTPException(502, str(e))
    return HTTPException(422, str(e))


def _dir(model_id: str):
    try:
        return registry.model_dir(cmconfig.models_dir(), model_id)
    except registry.RegistryError as e:
        raise HTTPException(404, str(e)) from e


@router.get("/models", response_model=list[CostModelSummary])
def list_models() -> list[dict]:
    return registry.list_models(cmconfig.models_dir())


@router.get("/models/{model_id}", response_model=CostModelDetail)
def get_model(model_id: str) -> dict:
    d = _dir(model_id)
    metrics = registry.read_json(d / "metrics.json") if (d / "metrics.json").exists() else {}
    plots = sorted(p.stem for p in (d / "plots").glob("*.png")) if (d / "plots").is_dir() else []
    return {
        "summary": registry.summarize(cmconfig.models_dir(), model_id),
        "card": registry.read_json(d / "model_card.json"),
        "metrics": json.loads(json.dumps(metrics)),
        "plots": plots,
    }


@router.get("/models/{model_id}/plots/{name}")
def get_plot(model_id: str, name: str) -> FileResponse:
    d = _dir(model_id)
    stem = name.removesuffix(".png")
    path = d / "plots" / f"{stem}.png"
    if not registry.PLOT_NAME_RE.match(stem) or not path.is_file():
        raise HTTPException(404, "unknown plot")
    return FileResponse(path, media_type="image/png")


@router.post("/predict", response_model=CostPrediction)
def predict(req: CostPredictRequest) -> CostPrediction:
    cfg, cd = cmconfig.load()
    tasks = _tasks(req.tasks)
    try:
        inference.require_active(cfg.models_dir, tasks)
        return _score(req.geometry.model_dump(), req.stand, tasks, cfg, cd)
    except _ERRORS as e:
        raise _http(e) from e


@router.post("/predict/batch", response_model=CostBatchPrediction)
def predict_batch(req: CostBatchRequest) -> CostBatchPrediction:
    cfg, cd = cmconfig.load()
    if len(req.features) > cfg.max_batch:
        raise HTTPException(422, f"at most {cfg.max_batch} features per request")
    tasks = _tasks(req.tasks)
    try:
        inference.require_active(cfg.models_dir, tasks)
    except _ERRORS as e:
        raise _http(e) from e
    items = []
    for i, f in enumerate(req.features):
        try:
            pred = _score(f.geometry.model_dump(), req.stand, tasks, cfg, cd)
            items.append(CostBatchItem(id=f.id, index=i, prediction=pred))
        except inference.DemUnavailable as e:
            raise _http(e) from e
        except (inference.InferenceError, inference.NoActiveModel) as e:
            items.append(CostBatchItem(id=f.id, index=i, error=str(e)))
    return CostBatchPrediction(items=items)


def _range(d: dict) -> dict:
    return {k: d[k] for k in ("p10", "p50", "p90")}


@router.post("/scan", response_model=ScanResponse)
def scan(req: ScanRequest) -> ScanResponse:
    """Score forest cells with both models and return profit (docs/COMUNA_PROFIT_SCAN_PLAN.md).

    Profit per m3 = timber price - exploitation - transport; P10 is the pessimistic end
    (price - P90 costs). Without an active transport model, profit uses exploitation only.
    """
    cfg, cd = cmconfig.load()
    if len(req.features) > cfg.max_batch:
        raise HTTPException(422, f"at most {cfg.max_batch} features per request")
    assump = cmconfig.profit_assumptions(cd)
    try:
        inference.require_active(cfg.models_dir, ["exploitation"])
    except _ERRORS as e:
        raise _http(e) from e
    tasks = ["exploitation"]
    if registry.active_id(cfg.models_dir, "transport") is not None:
        tasks.append("transport")
    stand = req.stand.model_dump() if req.stand else {}
    model_ids: dict[str, str | None] = {t: registry.active_id(cfg.models_dir, t) for t in TASKS}
    price = assump["timber_price_ron_m3"]
    items: list[ScanItem] = []
    for f in req.features:
        try:
            geom = inference.parse_geometry(f.geometry.model_dump())
            terrain = inference.terrain_for(geom, cd, cfg)
            cell = dict(stand)
            if f.properties.skid_m is not None:
                cell["extraction_distance_m"] = f.properties.skid_m
            if f.properties.haul_km is not None:
                cell["haul_km"] = f.properties.haul_km
            row = inference.build_row(terrain, cell)
            preds = inference.predict_row(row, terrain, tasks, cfg.models_dir)
        except inference.DemUnavailable as e:
            raise _http(e) from e
        except (inference.InferenceError, inference.NoActiveModel) as e:
            items.append(ScanItem(id=f.id, error=str(e)))
            continue
        ex, tr = preds["exploitation"], preds.get("transport")
        t10, t50, t90 = (tr["p10"], tr["p50"], tr["p90"]) if tr else (0.0, 0.0, 0.0)
        profit = {
            "p10": price - ex["p90"] - t90,
            "p50": price - ex["p50"] - t50,
            "p90": price - ex["p10"] - t10,
        }
        frac = 1.0 if f.properties.forest_fraction is None else f.properties.forest_fraction
        volume = (
            terrain["area_ha"] * frac * assump["standing_volume_m3_ha"] * assump["harvest_share"]
        )
        flags = set(ex["flags"]) | (set(tr["flags"]) if tr else {"no_transport_model"})
        drivers = sorted(
            ex["drivers"] + (tr["drivers"] if tr else []), key=lambda d: -abs(d["impact"])
        )
        items.append(
            ScanItem(
                id=f.id,
                exploit=_range(ex),
                transport=_range(tr) if tr else None,
                profit_ron_m3=profit,
                volume_m3=volume,
                profit_total_ron=profit["p50"] * volume,
                drivers=drivers[:6],
                flags=sorted(flags),
                terrain=_clean(terrain["features"]),
            )
        )
    return ScanResponse(model_ids=model_ids, assumptions=assump, items=items)

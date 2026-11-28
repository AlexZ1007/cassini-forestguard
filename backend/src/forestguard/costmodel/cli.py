"""``forestguard costmodel train|evaluate|list|activate|predict`` (docs/COST_MODEL_PLAN.md)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(
    help="Harvesting cost model: train, evaluate, activate and run predictions.",
    no_args_is_help=True,
)

ConfigOpt = Annotated[Path | None, typer.Option("--config", help="costdata.toml path")]


def _load(config: Path | None):
    from forestguard.costmodel import config as c

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    return c.load(config)


@app.command()
def train(
    dataset: Annotated[str, typer.Option(help="Dataset version (cd-...) or LATEST")] = "LATEST",
    task: Annotated[str, typer.Option(help="exploitation | transport | all")] = "all",
    force: Annotated[bool, typer.Option("--force", help="Train despite insufficient data")] = False,
    config: ConfigOpt = None,
) -> None:
    """Train the candidates, pick the best by grouped CV, write the model directory."""
    from forestguard.costmodel import TASKS
    from forestguard.costmodel.train import InsufficientDataError
    from forestguard.costmodel.train import train as run_train

    cfg, _ = _load(config)
    tasks = list(TASKS) if task == "all" else [task]
    if any(t not in TASKS for t in tasks):
        typer.echo(f"unknown task {task!r}; expected exploitation, transport or all", err=True)
        raise typer.Exit(2)
    refused = 0
    for t in tasks:
        try:
            r = run_train(t, cfg, dataset, force)
        except InsufficientDataError as e:
            typer.echo(f"{t}: {e}")
            refused += 1
            continue
        except FileNotFoundError as e:
            typer.echo(f"{t}: {e}", err=True)
            raise typer.Exit(1) from e
        warn = " [INSUFFICIENT DATA]" if r.insufficient_data else ""
        typer.echo(f"{t}: trained {r.model_id} ({r.selected}){warn} -> {r.model_dir}")
    if refused == len(tasks):
        typer.echo("nothing trained (insufficient data).")


@app.command()
def evaluate(
    model_id: Annotated[str, typer.Argument()],
    dataset: Annotated[
        str | None, typer.Option(help="Dataset to score on (default: its own)")
    ] = None,
    split: Annotated[str, typer.Option(help="test | train | all")] = "test",
    config: ConfigOpt = None,
) -> None:
    """Re-score a stored model on another export; writes <model>/evaluations/<dataset>/."""
    from forestguard.costmodel import evaluate as ev
    from forestguard.costmodel import registry

    cfg, _ = _load(config)
    try:
        d = registry.model_dir(cfg.models_dir, model_id)
        res = ev.evaluate_model(d, cfg, dataset, split)
    except (registry.RegistryError, FileNotFoundError) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(json.dumps({k: res[k] for k in ("scores", "improvement_vs_baseline_pct", "path")}))


@app.command("list")
def list_(config: ConfigOpt = None) -> None:
    """List stored models (* = active)."""
    from forestguard.costmodel import registry

    cfg, _ = _load(config)
    models = registry.list_models(cfg.models_dir)
    if not models:
        typer.echo(f"no models under {cfg.models_dir}")
        return
    for m in models:
        mae = "n/a" if m["mae"] is None else f"{m['mae']:.2f}"
        typer.echo(
            f"{'*' if m['active'] else ' '} {m['model_id']}  {m['task']:12s} {m['candidate']:16s} "
            f"{m['dataset_version']}  MAE({m['metrics_source']})={mae}"
            + ("  INSUFFICIENT DATA" if m["insufficient_data"] else "")
        )


@app.command()
def activate(
    model_id: Annotated[str, typer.Argument()],
    force: Annotated[bool, typer.Option("--force", help="Allow insufficient-data models")] = False,
    config: ConfigOpt = None,
) -> None:
    """Make a model the active one for its task."""
    from forestguard.costmodel import registry

    cfg, _ = _load(config)
    try:
        card = registry.activate(cfg.models_dir, model_id, force)
    except registry.RegistryError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(f"active {card['task']} model: {model_id}")


@app.command()
def predict(
    geojson: Annotated[Path, typer.Option(help="GeoJSON file (geometry, Feature or collection)")],
    task: Annotated[str, typer.Option(help="exploitation | transport | all")] = "all",
    volume_net_m3: Annotated[float | None, typer.Option()] = None,
    apv_area_ha: Annotated[float | None, typer.Option()] = None,
    extraction_distance_m: Annotated[float | None, typer.Option()] = None,
    harvest_year: Annotated[int | None, typer.Option()] = None,
    ds_code: Annotated[str | None, typer.Option()] = None,
    config: ConfigOpt = None,
) -> None:
    """Predict P10/P50/P90 for a polygon with the active models."""
    from forestguard.costmodel import TASKS, inference

    cfg, cd = _load(config)
    gj = json.loads(geojson.read_text(encoding="utf-8"))
    if gj.get("type") == "FeatureCollection":
        gj = gj["features"][0]
    if gj.get("type") == "Feature":
        gj = gj["geometry"]
    tasks = list(TASKS) if task == "all" else [task]
    stand = {
        "volume_net_m3": volume_net_m3,
        "apv_area_ha": apv_area_ha,
        "extraction_distance_m": extraction_distance_m,
        "harvest_year": harvest_year,
        "ds_code": ds_code,
    }
    try:
        inference.require_active(cfg.models_dir, tasks)
        terrain = inference.terrain_for(inference.parse_geometry(gj), cd, cfg)
        row = inference.build_row(terrain, stand)
        out = inference.predict_row(row, terrain, tasks, cfg.models_dir)
    except (inference.InferenceError, inference.NoActiveModel, inference.DemUnavailable) as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(json.dumps(out, indent=2))

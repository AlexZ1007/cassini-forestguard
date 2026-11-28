"""Command line interface: ``forestguard run|stage|ingest|simulate|serve`` [B2]."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
import uvicorn

app = typer.Typer(help="ForestGuard illegal logging detection pipeline.", no_args_is_help=True)


def _costdata_app() -> typer.Typer:
    from forestguard.costdata.cli import app as costdata_app

    return costdata_app


app.add_typer(_costdata_app(), name="costdata")


def _costmodel_app() -> typer.Typer:
    from forestguard.costmodel.cli import app as costmodel_app

    return costmodel_app


app.add_typer(_costmodel_app(), name="costmodel")


@app.command()
def run(
    aoi: str = typer.Option(..., help="Area of interest name, e.g. maramures"),
    before: str = typer.Option(..., help="Image date before the cut (YYYY-MM-DD)"),
    after: str = typer.Option(..., help="Image date after the cut (YYYY-MM-DD)"),
) -> None:
    """Run the full pipeline for an AOI and window."""
    typer.echo(f"run aoi={aoi} before={before} after={after}: not implemented")


@app.command()
def stage(
    n: Annotated[int, typer.Argument(min=1, max=5, help="Stage number 1..5")],
    run_dir: Annotated[Path, typer.Option(help="Run folder (inputs and outputs)")],
    data_dir: Annotated[Path, typer.Option(help="Data root with curated/")] = Path("data"),
) -> None:
    """Run a single pipeline stage [B2]."""
    from forestguard.pipeline.runner import run_stage

    try:
        run_stage(n, run_dir, data_dir)
    except NotImplementedError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(1) from e
    typer.echo(f"stage {n} done: {run_dir}")


@app.command()
def simulate(
    run_dir: Annotated[Path, typer.Option(help="Run folder for the simulated stage-1 output")],
    data_dir: Annotated[Path, typer.Option(help="Data root; writes <data_dir>/curated")] = Path(
        "data"
    ),
    seed: int = 42,
) -> None:
    """Write simulated loss areas + curated tables (stand-in until real data is wired)."""
    from forestguard.pipeline.simulated import simulate as run_simulate

    out = run_simulate(data_dir, run_dir, seed)
    typer.echo(f"simulated {len(out['zones'])} zones into {data_dir} / {run_dir}")


@app.command()
def ingest(
    kind: Annotated[
        str | None, typer.Option(help="tachograph | toll | sumal | deposits | vehicles")
    ] = None,
    src: Annotated[Path | None, typer.Option(help="Source CSV (with --kind)")] = None,
    all_dir: Annotated[
        Path | None, typer.Option("--all", help="Directory with <kind>*.csv files")
    ] = None,
    data_dir: Annotated[Path, typer.Option(help="Data root; writes <data_dir>/curated")] = Path(
        "data"
    ),
) -> None:
    """Convert source CSVs to curated (Geo)Parquet [D3-D8]."""
    from forestguard.ingest.convert import KINDS, convert_csv, curated_dest

    jobs: list[tuple[str, Path]] = []
    if all_dir is not None:
        jobs = [(k, f) for k in KINDS for f in sorted(all_dir.glob(f"{k}*.csv"))]
        if not jobs:
            typer.echo(f"no CSV files found in {all_dir}", err=True)
            raise typer.Exit(1)
    elif kind and src:
        jobs = [(kind, src)]
    else:
        typer.echo("give --kind and --src, or --all <dir>", err=True)
        raise typer.Exit(2)
    for k, f in jobs:
        if k not in KINDS:
            typer.echo(f"unknown kind {k!r}; expected one of {sorted(KINDS)}", err=True)
            raise typer.Exit(2)
        typer.echo(str(convert_csv(f, curated_dest(data_dir, k), k)))


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1"),
    port: int = typer.Option(8000),
    reload: bool = typer.Option(False, help="Auto-reload on code changes"),
) -> None:
    """Start the API server (uvicorn)."""
    uvicorn.run("forestguard.api.main:app", host=host, port=port, reload=reload)


if __name__ == "__main__":
    app()

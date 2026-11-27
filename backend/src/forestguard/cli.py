"""Command line interface: ``forestguard run|stage|serve`` [B2]."""

from __future__ import annotations

import typer
import uvicorn

app = typer.Typer(help="ForestGuard illegal logging detection pipeline.", no_args_is_help=True)


@app.command()
def run(
    aoi: str = typer.Option(..., help="Area of interest name, e.g. maramures"),
    before: str = typer.Option(..., help="Image date before the cut (YYYY-MM-DD)"),
    after: str = typer.Option(..., help="Image date after the cut (YYYY-MM-DD)"),
) -> None:
    """Run the full pipeline for an AOI and window."""
    typer.echo(f"run aoi={aoi} before={before} after={after}: not implemented")


@app.command()
def stage(n: int = typer.Argument(..., min=1, max=5, help="Stage number 1..5")) -> None:
    """Run a single pipeline stage."""
    typer.echo(f"stage {n}: not implemented")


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

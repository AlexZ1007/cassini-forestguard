"""``forestguard costdata …``: build the harvesting cost dataset (docs/COST_DATASET_SPEC.md)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

import typer

app = typer.Typer(
    help="Harvesting cost dataset pipeline (SEAP CSV -> parcels -> DEM -> dataset).",
    no_args_is_help=True,
)

ConfigOpt = Annotated[Path | None, typer.Option("--config", help="costdata.toml path")]
CsvOpt = Annotated[Path | None, typer.Option("--csv-dir", help="Override paths.csv_dir")]
RootOpt = Annotated[Path | None, typer.Option("--root", help="Override paths.root")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Recompute even if inputs are unchanged")]
OfflineOpt = Annotated[bool, typer.Option("--offline", help="Use cached downloads only")]


def _cfg(config: Path | None, csv_dir: Path | None, root: Path | None):
    from forestguard.costdata import config as c

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    return c.load(config, root=root, csv_dir=csv_dir)


def _echo(name: str, result: dict) -> None:
    typer.echo(f"{name}: {json.dumps(result, default=str) if result else 'up to date'}")


@app.command()
def ingest(
    config: ConfigOpt = None, csv_dir: CsvOpt = None, root: RootOpt = None, force: ForceOpt = False
) -> None:
    """1. Extractor CSVs -> typed Parquet (20_extracted)."""
    from forestguard.costdata.stages import ingest as s

    _echo("ingest", s.run(_cfg(config, csv_dir, root), force))


@app.command()
def observations(
    config: ConfigOpt = None, csv_dir: CsvOpt = None, root: RootOpt = None, force: ForceOpt = False
) -> None:
    """2. Lot-level economic observations + UA references (30_interim)."""
    from forestguard.costdata.stages import observations as s

    _echo("observations", s.run(_cfg(config, csv_dir, root), force))


@app.command()
def parcels(
    config: ConfigOpt = None,
    csv_dir: CsvOpt = None,
    root: RootOpt = None,
    offline: OfflineOpt = False,
) -> None:
    """3. Download district polygons (cached), match UAs, apply parcel_locations.csv."""
    from forestguard.costdata.stages import parcels as s

    _echo("parcels", s.run(_cfg(config, csv_dir, root), offline=offline))


@app.command()
def terrain(
    config: ConfigOpt = None,
    csv_dir: CsvOpt = None,
    root: RootOpt = None,
    force: ForceOpt = False,
    offline: OfflineOpt = False,
) -> None:
    """4. DEM tiles (downloaded on demand) -> terrain features per parcel (50_features)."""
    from forestguard.costdata.stages import terrain as s

    _echo("terrain", s.run(_cfg(config, csv_dir, root), force, offline))


@app.command()
def build(
    config: ConfigOpt = None, csv_dir: CsvOpt = None, root: RootOpt = None, force: ForceOpt = False
) -> None:
    """5. Integrate, validate, export a versioned dataset (60_datasets/<version>)."""
    from forestguard.costdata.stages import build as s

    _echo("build", s.run(_cfg(config, csv_dir, root), force))


@app.command()
def run(
    config: ConfigOpt = None,
    csv_dir: CsvOpt = None,
    root: RootOpt = None,
    force: ForceOpt = False,
    offline: OfflineOpt = False,
) -> None:
    """Run all stages in order (unchanged stages are skipped)."""
    from forestguard.costdata.stages import build as s5
    from forestguard.costdata.stages import ingest as s1
    from forestguard.costdata.stages import observations as s2
    from forestguard.costdata.stages import parcels as s3
    from forestguard.costdata.stages import terrain as s4

    cfg = _cfg(config, csv_dir, root)
    _echo("ingest", s1.run(cfg, force))
    _echo("observations", s2.run(cfg, force))
    _echo("parcels", s3.run(cfg, offline=offline))
    _echo("terrain", s4.run(cfg, force, offline))
    _echo("build", s5.run(cfg, force))


@app.command()
def status(config: ConfigOpt = None, csv_dir: CsvOpt = None, root: RootOpt = None) -> None:
    """Row counts of every table and the latest dataset version."""
    import pyarrow.parquet as pq

    cfg = _cfg(config, csv_dir, root)
    typer.echo(f"csv_dir: {cfg.paths.csv_dir}\nroot:    {cfg.paths.root}")
    for d in (cfg.paths.extracted, cfg.paths.interim, cfg.paths.features):
        for p in sorted(d.glob("*.parquet")):
            typer.echo(
                f"  {p.relative_to(cfg.paths.root).as_posix():55s} "
                f"{pq.read_metadata(p).num_rows:>8}"
            )
    latest = cfg.paths.datasets / "LATEST"
    if latest.exists():
        v = latest.read_text(encoding="utf-8").strip()
        rep = cfg.paths.datasets / v / "validation_report.json"
        typer.echo(f"latest dataset: {v}")
        if rep.exists():
            r = json.loads(rep.read_text(encoding="utf-8"))
            typer.echo(f"  eligible: {r['eligible']}\n  exclusions: {r['exclusion_reasons']}")

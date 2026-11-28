"""Orchestrates stages 1..5 for (aoi, t_before, t_after) and writes the run manifest.

Implements B2 (stages run alone or in order); the run manifest (N2) is still to do.
Every stage takes ``(run_dir, data_dir)``: it reads ``data_dir/curated`` and earlier stages'
files in ``run_dir`` and writes its own files to ``run_dir``.  Stage 5 (P5.1-P5.6) reads only
the stage 2-4 files in ``run_dir``, so it can be re-run alone after stage 2.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from . import s1_loss, s2_permits, s3_vehicles, s4_stops, s5_journey

STAGES: dict[int, Callable[[Path, Path], None]] = {
    1: s1_loss.run,
    2: s2_permits.run,
    3: s3_vehicles.run,
    4: s4_stops.run,
    5: s5_journey.run,
}

# stages 2-4 are one shared lookup (zone_lookup.lookup_all): running 2 also writes 3 and 4;
# stage 5 then builds journeys + cases from those files
PIPELINE_ORDER = (1, 2, 5)


def run_stage(n: int, run_dir: Path, data_dir: Path) -> None:
    if n not in STAGES:
        raise ValueError(f"stage must be 1..5, got {n}")
    STAGES[n](Path(run_dir), Path(data_dir))


def write_params(run_dir: Path, aoi: str, before: str, after: str) -> None:
    """Record the run inputs; stage 1 reads ``before`` / ``after`` (snapshot labels or dates)."""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "params.json").write_text(
        json.dumps({"aoi": aoi, "before": before, "after": after}, indent=2)
    )


def run_pipeline(aoi: str, before: str, after: str, run_dir: Path, data_dir: Path) -> None:
    write_params(run_dir, aoi, before, after)
    for n in PIPELINE_ORDER:
        run_stage(n, run_dir, data_dir)

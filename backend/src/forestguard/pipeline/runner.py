"""Orchestrates stages 1..5 for (aoi, t_before, t_after) and writes the run manifest.

Will implement: B2, B3, N2 (stub). Stages are looked up by number so one can run alone.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from . import s1_loss, s2_permits, s3_vehicles, s4_stops, s5_journey

STAGES: dict[int, Callable[[Path], None]] = {
    1: s1_loss.run,
    2: s2_permits.run,
    3: s3_vehicles.run,
    4: s4_stops.run,
    5: s5_journey.run,
}


def run_stage(n: int, run_dir: Path) -> None:
    if n not in STAGES:
        raise ValueError(f"stage must be 1..5, got {n}")
    STAGES[n](run_dir)


def run_pipeline(aoi: str, before: str, after: str, run_dir: Path) -> None:
    for n in sorted(STAGES):
        run_stage(n, run_dir)

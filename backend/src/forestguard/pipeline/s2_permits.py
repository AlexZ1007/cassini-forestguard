"""Stage 2: SUMAL permit check and risk zones [P2.1-P2.6].

Stages 2-4 share one per-zone lookup (``zone_lookup.lookup_all``), which writes the
s2_*, s3_* and s4_* files together, so running any of them alone refreshes all three.
"""

from __future__ import annotations

from pathlib import Path

from .zone_lookup import lookup_all


def run(run_dir: Path, data_dir: Path) -> None:
    lookup_all(data_dir, run_dir)

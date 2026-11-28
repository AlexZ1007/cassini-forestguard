"""Stage 4: classify stops, border events, hand-offs and multi-hop routes [P4.1-P4.4].

Stages 2-4 share one per-zone lookup (``zone_lookup.lookup_all``), which writes the
s2_*, s3_* and s4_* files together (``s4_stops``, ``s4_border_events``, ``s4_handoffs``,
``s4_hops``), so running any of them alone refreshes all three.
"""

from __future__ import annotations

from pathlib import Path

from .zone_lookup import lookup_all


def run(run_dir: Path, data_dir: Path) -> None:
    lookup_all(data_dir, run_dir)

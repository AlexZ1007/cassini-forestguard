"""DuckDB connection + read-only views over Parquet in data/curated and data/runs.

Will implement: storage layer of ARCHITECTURE section 3 (stub).
"""

from __future__ import annotations

from pathlib import Path


def connect(data_dir: Path) -> None:
    raise NotImplementedError("DuckDB store is not implemented yet")

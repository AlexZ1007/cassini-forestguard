"""CDSE download to COG: Sentinel-2 L2A, Sentinel-1 GRD and CLMS Tree Cover Density.

Will implement: D1, D2, P1.1 (stub).
"""

from __future__ import annotations

from pathlib import Path


def download_scenes(aoi: str, before: str, after: str, out_dir: Path) -> list[Path]:
    raise NotImplementedError("Copernicus ingest is not implemented yet (D1, D2, P1.1)")

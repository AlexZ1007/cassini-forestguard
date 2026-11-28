"""Settings for the cost dataset pipeline, read from ``backend/costdata.toml``."""

from __future__ import annotations

import hashlib
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parents[3] / "costdata.toml"
REFERENCE_DIR = Path(__file__).resolve().parent / "reference"
CODE_VERSION = "costdata-0.1.0"


@dataclass(frozen=True)
class Paths:
    csv_dir: Path
    manual_dir: Path
    root: Path

    @property
    def raw(self) -> Path:
        return self.root / "10_raw"

    @property
    def extracted(self) -> Path:
        return self.root / "20_extracted"

    @property
    def interim(self) -> Path:
        return self.root / "30_interim"

    @property
    def features(self) -> Path:
        return self.root / "50_features"

    @property
    def datasets(self) -> Path:
        return self.root / "60_datasets"


@dataclass(frozen=True)
class Config:
    paths: Paths
    arcgis: dict
    dem: dict
    terrain: dict
    dataset: dict
    source: Path = field(default=DEFAULT_CONFIG)

    def section_hash(self, *names: str) -> str:
        blob = json.dumps({n: getattr(self, n) for n in names}, sort_keys=True, default=str)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


def load(path: Path | None = None, root: Path | None = None, csv_dir: Path | None = None) -> Config:
    path = Path(path or os.environ.get("FORESTGUARD_COSTDATA_CONFIG") or DEFAULT_CONFIG)
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    base = path.resolve().parent
    p = raw["paths"]
    paths = Paths(
        csv_dir=Path(csv_dir) if csv_dir else (base / p["csv_dir"]).resolve(),
        manual_dir=(base / p["manual_dir"]).resolve(),
        root=Path(root) if root else (base / p["root"]).resolve(),
    )
    dem = dict(raw["dem"])
    if dem.get("file"):
        dem["file"] = str((base / dem["file"]).resolve())
    return Config(paths, raw["arcgis"], dem, raw["terrain"], raw["dataset"], path)

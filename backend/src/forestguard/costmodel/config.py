"""Settings for the cost model: paths, guards, seeds. ``[costmodel]`` section of costdata.toml."""

from __future__ import annotations

import os
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path

from forestguard.costdata import config as cdconfig

MODELS_DIR_ENV = "FORESTGUARD_COSTMODEL_DIR"


@dataclass(frozen=True)
class CostModelConfig:
    models_dir: Path
    datasets_dir: Path
    min_rows: int = 30
    min_groups: int = 3
    seed: int = 42
    max_area_ha: float = 2000.0
    max_batch: int = 200
    max_nodata_fraction: float = 0.5
    hgb_max_iter: int = 300

    def hyper(self) -> dict:
        """Settings that influence the fitted model (part of the model id hash)."""
        d = asdict(self)
        for k in ("models_dir", "datasets_dir", "max_area_ha", "max_batch", "max_nodata_fraction"):
            d.pop(k)
        return d


def load(config_path: Path | None = None) -> tuple[CostModelConfig, cdconfig.Config]:
    """Return (cost model settings, costdata config). Env ``FORESTGUARD_COSTMODEL_DIR`` wins."""
    cd = cdconfig.load(config_path)
    raw: dict = {}
    if cd.source.exists():
        raw = tomllib.loads(cd.source.read_text(encoding="utf-8")).get("costmodel", {})
    base = cd.source.resolve().parent
    if env := os.environ.get(MODELS_DIR_ENV):
        models_dir = Path(env)
    elif raw.get("models_dir"):
        models_dir = (base / raw["models_dir"]).resolve()
    else:
        models_dir = cd.paths.root.parent / "costmodel" / "models"
    known = {k: raw[k] for k in CostModelConfig.__dataclass_fields__ if k in raw}
    known.pop("models_dir", None)
    known.pop("datasets_dir", None)
    return CostModelConfig(models_dir=models_dir, datasets_dir=cd.paths.datasets, **known), cd


def models_dir() -> Path:
    """Models directory for the API/registry (re-read each call so tests can monkeypatch env)."""
    return load()[0].models_dir


PROFIT_DEFAULTS = {
    "timber_price_ron_m3": 330.0,
    "standing_volume_m3_ha": 280.0,
    "harvest_share": 0.25,
}


def profit_assumptions(cd: cdconfig.Config) -> dict[str, float]:
    """``[costmodel.profit]`` of costdata.toml over the code defaults (flat, not per-cell data)."""
    raw: dict = {}
    if cd.source.exists():
        raw = tomllib.loads(cd.source.read_text(encoding="utf-8")).get("costmodel", {})
    prof = raw.get("profit", {})
    return {k: float(prof.get(k, v)) for k, v in PROFIT_DEFAULTS.items()}

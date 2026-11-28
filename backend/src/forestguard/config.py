"""Load ``config.toml`` into typed settings [N2]."""

from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel


class Stage1(BaseModel):
    TCD_MIN: float = 30
    NDVI_FOREST_MIN: float = 0.6
    NDVI_DROP: float = 0.25
    NBR_DROP: float = 0.20
    NDVI_AFTER_MAX: float = 0.50
    MIN_CELLS: int = 3
    CLOUD_MAX: float = 0.40
    SAR_DROP_DB: float = 3.0
    MIN_AREA_HA: float = 0.5


class Stage2(BaseModel):
    PERMIT_RADIUS_M: float = 100
    PERMIT_LOOKBACK_DAYS: int = 30
    LEGAL_COVERAGE_MIN: float = 0.5


class Stage3(BaseModel):
    VEHICLE_MARGIN_M: float = 2000
    HAUL_GRACE_DAYS: int = 7
    STOP_SPEED_KMH: float = 3.0
    STOP_MIN_DURATION_MIN: int = 20
    JOURNEY_HORIZON_DAYS: int = 5
    TOLL_MATCH_M: float = 300
    TOLL_MATCH_MIN: int = 10
    GAP_MAX_MIN: int = 30


class Stage4(BaseModel):
    DEPOSIT_MATCH_M: float = 150
    BORDER_MATCH_M: float = 1000
    BORDER_NAME_SEARCH_M: float = 25000
    HANDOFF_WINDOW_H: int = 72
    HANDOFF_DECAY_H: float = 24.0
    class_weights: dict[str, float] = {"log_truck": 1.0, "trailer": 0.8, "van": 0.3, "other": 0.1}


class EdgeWeights(BaseModel):
    stop_duration: float = 0.3
    toll_consistency: float = 0.4
    handoff: float = 0.3


class SeverityWeights(BaseModel):
    area_ha: float = 0.25
    classification: float = 0.2
    journey_confidence: float = 0.25
    border_crossed: float = 0.15
    tamper_flag: float = 0.1
    unregistered_deposit: float = 0.05


class Stage5(BaseModel):
    MAX_HOPS: int = 4
    MIN_JOURNEY_CONF: float = 0.2
    TOP_N_JOURNEYS: int = 3
    STOP_DURATION_FULL_MIN: float = 120
    TOLL_CONSISTENCY_MISSING: float = 0.5
    SEVERITY_AREA_HA_CAP: float = 10.0
    edge_weights: EdgeWeights = EdgeWeights()
    severity_weights: SeverityWeights = SeverityWeights()
    classification_scores: dict[str, float] = {"illegal": 1.0, "partial": 0.5}


class Settings(BaseModel):
    stage1: Stage1 = Stage1()
    stage2: Stage2 = Stage2()
    stage3: Stage3 = Stage3()
    stage4: Stage4 = Stage4()
    stage5: Stage5 = Stage5()


def default_config_path() -> Path:
    """FORESTGUARD_CONFIG, else ./config.toml, else backend/config.toml next to the package."""
    env = os.environ.get("FORESTGUARD_CONFIG")
    if env:
        return Path(env)
    cwd = Path.cwd() / "config.toml"
    if cwd.exists():
        return cwd
    return Path(__file__).resolve().parents[2] / "config.toml"


def load_settings(path: Path | None = None) -> Settings:
    with open(path or default_config_path(), "rb") as f:
        return Settings.model_validate(tomllib.load(f))


@lru_cache
def get_settings() -> Settings:
    return load_settings()

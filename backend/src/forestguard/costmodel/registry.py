"""Model registry: list stored models, ACTIVE pointer per task, cached loading."""

from __future__ import annotations

import json
import re
from pathlib import Path

from forestguard.costmodel import TASKS
from forestguard.costmodel.model import CostModel

MODEL_ID_RE = re.compile(r"^cm-[a-z]+-[0-9a-f]{12}$")
PLOT_NAME_RE = re.compile(r"^[a-z0-9_]+$")


class RegistryError(RuntimeError):
    pass


def _pointer(models_dir: Path, task: str) -> Path:
    return models_dir / f"ACTIVE_{task}"


def active_id(models_dir: Path, task: str) -> str | None:
    p = _pointer(models_dir, task)
    if not p.exists():
        return None
    mid = p.read_text(encoding="utf-8").strip()
    return mid if (models_dir / mid / "model.joblib").exists() else None


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def model_dir(models_dir: Path, model_id: str) -> Path:
    """Directory of a stored model; rejects ids that are not well-formed (no path traversal)."""
    if not MODEL_ID_RE.match(model_id):
        raise RegistryError(f"invalid model id {model_id!r}")
    d = models_dir / model_id
    if not (d / "model_card.json").exists():
        raise RegistryError(f"unknown model {model_id}")
    return d


def summarize(models_dir: Path, model_id: str) -> dict:
    d = models_dir / model_id
    card = read_json(d / "model_card.json")
    metrics = read_json(d / "metrics.json") if (d / "metrics.json").exists() else {}
    test = metrics.get("test") or {}
    cv = metrics.get("cv") or {}
    head = test if test.get("n") else cv
    return {
        "model_id": model_id,
        "task": card["task"],
        "dataset_version": card["dataset_version"],
        "created_at": card["created_at"],
        "candidate": card.get("candidate", ""),
        "active": active_id(models_dir, card["task"]) == model_id,
        "insufficient_data": bool(card.get("insufficient_data")),
        "n_train": card.get("n_train", 0),
        "n_test": card.get("n_test", 0),
        "mae": head.get("mae"),
        "r2": head.get("r2"),
        "coverage_p10_p90": head.get("coverage_p10_p90"),
        "metrics_source": "test" if test.get("n") else ("cv" if cv.get("n") else None),
    }


def list_models(models_dir: Path) -> list[dict]:
    if not models_dir.is_dir():
        return []
    out = []
    for d in sorted(models_dir.iterdir()):
        if d.is_dir() and MODEL_ID_RE.match(d.name) and (d / "model_card.json").exists():
            out.append(summarize(models_dir, d.name))
    out.sort(key=lambda m: m["created_at"], reverse=True)
    return out


def activate(models_dir: Path, model_id: str, allow_insufficient: bool = False) -> dict:
    d = model_dir(models_dir, model_id)
    card = read_json(d / "model_card.json")
    if card.get("insufficient_data") and not allow_insufficient:
        raise RegistryError(
            f"model {model_id} was trained on insufficient data; "
            "refusing to activate (use --force to override)"
        )
    _pointer(models_dir, card["task"]).write_text(model_id, encoding="utf-8")
    return card


_cache: dict[tuple[str, float], CostModel] = {}


def load_model(models_dir: Path, model_id: str) -> CostModel:
    d = model_dir(models_dir, model_id)
    path = d / "model.joblib"
    key = (str(path), path.stat().st_mtime)
    if key not in _cache:
        for k in [k for k in _cache if k[0] == key[0]]:
            del _cache[k]
        _cache[key] = CostModel.load(path)
    return _cache[key]


def load_active(models_dir: Path, task: str) -> tuple[str, CostModel, dict] | None:
    """(model_id, model, card) of the active model of ``task``, or None."""
    if task not in TASKS:
        raise RegistryError(f"unknown task {task!r}")
    mid = active_id(models_dir, task)
    if mid is None:
        return None
    return mid, load_model(models_dir, mid), read_json(models_dir / mid / "model_card.json")

"""Training: candidates compared by grouped CV, selection, held-out test, artifacts.

Splits come from the dataset (spec 11.4): ``split == "test"`` is never used for selection,
``cv_fold`` defines the grouped CV folds on the rest. No re-splitting happens here.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import joblib
import matplotlib
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import sklearn

from forestguard.costmodel import CODE_VERSION, TASKS, evaluate, features
from forestguard.costmodel.config import CostModelConfig
from forestguard.costmodel.model import KINDS, CostModel, fit_candidate


class InsufficientDataError(RuntimeError):
    """Not enough eligible rows / districts to train (use --force to override)."""


@dataclass
class TrainResult:
    model_id: str
    model_dir: Path
    selected: str
    insufficient_data: bool


def resolve_dataset(cfg: CostModelConfig, dataset: str | None) -> tuple[str, Path]:
    version = dataset or "LATEST"
    if version == "LATEST":
        latest = cfg.datasets_dir / "LATEST"
        if not latest.exists():
            raise FileNotFoundError(f"no LATEST dataset under {cfg.datasets_dir}")
        version = latest.read_text(encoding="utf-8").strip()
    d = cfg.datasets_dir / version
    if not d.is_dir():
        raise FileNotFoundError(f"dataset {version} not found under {cfg.datasets_dir}")
    return version, d


def load_training_table(dataset_dir: Path, task: str) -> tuple[pd.DataFrame, list[dict]]:
    """Eligible rows of ``train_<task>.parquet`` with a positive target."""
    df = pq.read_table(dataset_dir / f"train_{task}.parquet").to_pandas()
    if "train_eligible" in df:
        df = df[df["train_eligible"].fillna(False).astype(bool)]
    df = df[df["target"].notna() & (df["target"] > 0)].reset_index(drop=True)
    return df, features.load_schema(dataset_dir)


def model_id_for(task: str, dataset_version: str, cfg: CostModelConfig, fs) -> str:
    blob = json.dumps(
        {
            "task": task,
            "dataset": dataset_version,
            "config": cfg.hyper(),
            "code": CODE_VERSION,
            "features": fs.to_dict(),
        },
        sort_keys=True,
    )
    return f"cm-{task}-{hashlib.sha256(blob.encode()).hexdigest()[:12]}"


def _offsets(y: np.ndarray, mid: np.ndarray) -> tuple[float, float]:
    r = np.log(y) - np.log(mid)
    return float(np.quantile(r, 0.1)), float(np.quantile(r, 0.9))


def _with_offsets(oof: np.ndarray, off: tuple[float, float]) -> np.ndarray:
    mid = oof[:, 1]
    return np.sort(np.column_stack([mid * np.exp(off[0]), mid, mid * np.exp(off[1])]), axis=1)


def _agg(per_fold: list[dict], key: str) -> tuple[float | None, float | None]:
    v = [m[key] for m in per_fold if m.get(key) is not None]
    return (float(np.mean(v)), float(np.std(v))) if v else (None, None)


def cross_validate(
    X: pd.DataFrame,
    y: np.ndarray,
    w: np.ndarray,
    folds: np.ndarray,
    fs: features.FeatureSet,
    cfg: CostModelConfig,
) -> dict[str, dict]:
    """Grouped CV (dataset folds) for every candidate. Returns per-candidate results + OOF preds."""
    ids = sorted({int(f) for f in folds if not pd.isna(f)})
    results: dict[str, dict] = {}
    if len(ids) < 2:
        return results
    for kind in KINDS:
        oof = np.full((len(y), 3), np.nan)
        try:
            for f in ids:
                va, tr = folds == f, folds != f
                if not tr.any():
                    continue
                fit = fit_candidate(kind, X[tr], y[tr], w[tr], fs, cfg.seed, cfg.hgb_max_iter)
                oof[va] = fit.predict(X[va])
        except Exception as e:  # a candidate that cannot fit on tiny data must not stop training
            results[kind] = {"error": f"{type(e).__name__}: {e}"[:200]}
            continue
        off = None
        if kind == "ridge":
            off = _offsets(y, oof[:, 1])
            oof = _with_offsets(oof, off)
        per_fold = [evaluate.regression_metrics(y[folds == f], *oof[folds == f].T) for f in ids]
        mae_m, mae_s = _agg(per_fold, "mae")
        results[kind] = {
            "oof": oof,
            "offsets": off,
            "mae_mean": mae_m,
            "mae_std": mae_s,
            "r2_mean": _agg(per_fold, "r2")[0],
            "rmse_mean": _agg(per_fold, "rmse")[0],
            "per_fold": per_fold,
            "pooled": evaluate.regression_metrics(y, *oof.T),
        }
    return results


def _choose(results: dict[str, dict]) -> str:
    ok = [k for k in KINDS if k in results and "oof" in results[k]]
    if not ok:
        return "baseline_median"
    return min(ok, key=lambda k: (results[k]["mae_mean"], KINDS.index(k)))


def _pred_frame(df: pd.DataFrame, p: np.ndarray, fold=None) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            "obs_id": df["obs_id"].to_numpy(),
            "target": df["target"].to_numpy(dtype=float),
            "p10": p[:, 0],
            "p50": p[:, 1],
            "p90": p[:, 2],
            "fold": fold if fold is not None else np.nan,
        }
    )
    for c in ("ds_code", "harvest_year"):
        out[c] = df[c].to_numpy() if c in df else None
    return out


def train(
    task: str,
    cfg: CostModelConfig,
    dataset: str | None = "LATEST",
    force: bool = False,
) -> TrainResult:
    if task not in TASKS:
        raise ValueError(f"unknown task {task!r}; expected one of {TASKS}")
    version, ddir = resolve_dataset(cfg, dataset)
    df, schema = load_training_table(ddir, task)
    n_rows = len(df)
    n_groups = int(df["group_os"].nunique()) if n_rows else 0
    warnings: list[str] = []
    if n_rows < cfg.min_rows:
        warnings.append(f"only {n_rows} eligible rows (min_rows = {cfg.min_rows})")
    if n_groups < cfg.min_groups:
        warnings.append(f"only {n_groups} distinct group_os values (min_groups = {cfg.min_groups})")
    insufficient = bool(warnings)
    if insufficient and not force:
        raise InsufficientDataError(
            f"insufficient data for task '{task}' in dataset {version}: "
            + "; ".join(warnings)
            + ". Refusing to train (use --force to write a model flagged as insufficient)."
        )

    fs = features.select_features(schema, task, list(df.columns))
    train_df = df[df["split"] == "train"].reset_index(drop=True)
    test_df = df[df["split"] == "test"].reset_index(drop=True)
    if train_df.empty:
        raise InsufficientDataError(
            f"task '{task}' in dataset {version} has no rows in the train split; cannot fit"
        )
    X = features.build_frame(train_df, fs)
    y = train_df["target"].to_numpy(dtype=float)
    w = train_df["sample_weight_dedup"].fillna(1.0).to_numpy(dtype=float)
    folds = train_df["cv_fold"].to_numpy(dtype=float)

    cv = cross_validate(X, y, w, folds, fs, cfg)
    selected = _choose(cv)
    if not cv:
        warnings.append("fewer than 2 CV folds available: candidates not compared, baseline used")
    sel = cv.get(selected, {})
    final = fit_candidate(
        selected, X, y, w, fs, cfg.seed, cfg.hgb_max_iter, offsets=sel.get("offsets")
    )
    model = CostModel.build(task, final, X)
    baseline = fit_candidate("baseline_median", X, y, w, fs, cfg.seed)
    base_p = np.exp(np.array(baseline.const))

    preds: dict[str, pd.DataFrame] = {}
    metrics: dict = {
        "selected": selected,
        "insufficient_data": insufficient,
        "candidates": {
            k: (
                {"error": v["error"]}
                if "error" in v
                else {kk: vv for kk, vv in v.items() if kk not in ("oof", "offsets")}
            )
            for k, v in cv.items()
        },
        "cv": None,
        "test": None,
    }
    if sel:
        preds["cv"] = _pred_frame(train_df, sel["oof"], folds)
        metrics["cv"] = sel["pooled"]
        base_cv = cv.get("baseline_median", {})
        metrics["baseline_cv_mae"] = base_cv.get("pooled", {}).get("mae")
    X_test = None
    base_test_mae = None
    if len(test_df):
        X_test = features.build_frame(test_df, fs)
        yt = test_df["target"].to_numpy(dtype=float)
        pt = model.fitted.predict(X_test)
        preds["test"] = _pred_frame(test_df, pt)
        metrics["test"] = evaluate.regression_metrics(yt, *pt.T)
        base_test_mae = float(np.abs(yt - base_p[1]).mean())
    metrics["baseline_test_mae"] = base_test_mae
    metrics["improvement_vs_baseline_pct"] = {
        "cv": evaluate.improvement_pct(
            (metrics["cv"] or {}).get("mae"), metrics.get("baseline_cv_mae")
        ),
        "test": evaluate.improvement_pct((metrics["test"] or {}).get("mae"), base_test_mae),
    }
    main = preds.get("test", preds.get("cv"))
    metrics["breakdown"] = (
        {c: evaluate.breakdown(main, c) for c in ("ds_code", "harvest_year")}
        if (main is not None)
        else {}
    )
    if X_test is not None and len(X_test) >= 10:
        imp_X, imp_y, imp_src = X_test, test_df["target"].to_numpy(dtype=float), "test"
    else:
        imp_X, imp_y, imp_src = X, y, "train"
    metrics["feature_importance"] = evaluate.permutation_importance(model, imp_X, imp_y, cfg.seed)
    metrics["feature_importance_source"] = imp_src

    model_id = model_id_for(task, version, cfg, fs)
    manifest = {}
    if (ddir / "manifest.json").exists():
        manifest = json.loads((ddir / "manifest.json").read_text(encoding="utf-8"))
    roles = {c["name"]: c["role"] for c in schema}
    card = {
        "model_id": model_id,
        "task": task,
        "unit": "RON/m3",
        "target_column": "target",
        "dataset_version": version,
        "dataset_dem_version": manifest.get("dem_version"),
        "dataset_terrain_version": manifest.get("terrain_version"),
        "features": {**fs.to_dict(), "roles": {c: roles.get(c, "F") for c in fs.all}},
        "candidate": selected,
        "hyperparameters": {
            **cfg.hyper(),
            "hgb": {"max_depth": 3, "learning_rate": 0.05, "l2_regularization": 1.0},
            "ridge_offsets_log": sel.get("offsets"),
        },
        "n_eligible": n_rows,
        "n_groups": n_groups,
        "n_train": int(len(train_df)),
        "n_test": int(len(test_df)),
        "training_ranges": model.ranges,
        "baseline": {"p10": float(base_p[0]), "p50": float(base_p[1]), "p90": float(base_p[2])},
        "insufficient_data": insufficient,
        "warnings": warnings,
        "libraries": {
            "scikit-learn": sklearn.__version__,
            "pandas": pd.__version__,
            "numpy": np.__version__,
            "joblib": joblib.__version__,
            "matplotlib": matplotlib.__version__,
        },
        "code_version": CODE_VERSION,
        "created_at": datetime.now(UTC).isoformat(),
    }

    cfg.models_dir.mkdir(parents=True, exist_ok=True)
    final_dir = cfg.models_dir / model_id
    tmp = cfg.models_dir / f".{model_id}.tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    model.save(tmp / "model.joblib")
    for key, name in (("cv", "predictions_cv.parquet"), ("test", "predictions_test.parquet")):
        if key in preds:
            preds[key].to_parquet(tmp / name, index=False)
    plots = evaluate.make_plots(tmp / "plots", preds, metrics["feature_importance"])
    (tmp / "metrics.json").write_text(json.dumps(metrics, indent=2, default=str), encoding="utf-8")
    (tmp / "model_card.json").write_text(json.dumps(card, indent=2, default=str), encoding="utf-8")
    (tmp / "REPORT.md").write_text(evaluate.render_report(card, metrics, plots), encoding="utf-8")
    if final_dir.exists():
        shutil.rmtree(final_dir)
    tmp.rename(final_dir)
    return TrainResult(model_id, final_dir, selected, insufficient)

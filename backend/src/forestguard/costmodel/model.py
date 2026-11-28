"""Candidates (baseline / ridge / hgb), the fitted ``CostModel`` wrapper, drivers and OOD checks."""

from __future__ import annotations

from dataclasses import dataclass, field

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import RidgeCV
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

from forestguard.costmodel.features import FeatureSet

KINDS = ("baseline_median", "ridge", "hgb")
QUANTILES = (0.1, 0.5, 0.9)
LABELS = {
    "agg_slope_mean": "Mean slope",
    "agg_slope_p90": "Steep-slope share (P90 slope)",
    "agg_slope_pct_gt_20": "Area steeper than 20 deg",
    "agg_slope_pct_gt_30": "Area steeper than 30 deg",
    "agg_elev_mean": "Mean elevation",
    "agg_elev_range": "Elevation range",
    "agg_tri_mean": "Terrain ruggedness",
    "agg_relief_r1000_mean": "Local relief (1 km)",
    "agg_area_ha": "Polygon area",
    "volume_net_m3": "Net volume",
    "volume_gross_m3": "Gross volume",
    "volume_per_ha_m3": "Volume per hectare",
    "apv_area_ha": "APV area",
    "extraction_distance_m": "Extraction distance",
    "haul_km": "Haul distance (km)",
    "skidding_distance_class_m": "Skidding distance class",
    "harvest_year": "Harvest year",
    "ds_code": "Forest directorate",
    "dominant_species": "Dominant species",
}


def feature_label(name: str) -> str:
    if name in LABELS:
        return LABELS[name]
    base = name.removeprefix("agg_").removeprefix("share_").replace("_", " ")
    return ("Share of " + base) if name.startswith("share_") else base.capitalize()


# --- candidates ----------------------------------------------------------------------------------


def _wquantile(y: np.ndarray, w: np.ndarray, q: float) -> float:
    o = np.argsort(y)
    y, w = y[o], w[o]
    c = np.cumsum(w) - 0.5 * w
    return float(np.interp(q * w.sum(), c, y))


def _preprocessor(fs: FeatureSet, kind: str) -> ColumnTransformer:
    num, cat = list(fs.numeric), list(fs.categorical)
    parts: list = []
    if kind == "ridge":
        if num:
            num_pipe = Pipeline(
                [
                    ("imp", SimpleImputer(strategy="median", keep_empty_features=True)),
                    ("sc", StandardScaler()),
                ]
            )
            parts.append(("num", num_pipe, num))
        if cat:
            cat_imp = SimpleImputer(
                strategy="constant", fill_value="missing", keep_empty_features=True
            )
            cat_pipe = Pipeline([("imp", cat_imp), ("oh", OneHotEncoder(handle_unknown="ignore"))])
            parts.append(("cat", cat_pipe, cat))
    else:  # hgb: native NaN; categories as ordinals, unknown/missing -> NaN
        if num:
            parts.append(("num", "passthrough", num))
        if cat:
            enc = OrdinalEncoder(
                handle_unknown="use_encoded_value",
                unknown_value=np.nan,
                encoded_missing_value=np.nan,
            )
            parts.append(("cat", enc, cat))
    return ColumnTransformer(parts, remainder="drop", sparse_threshold=0.0)


def _make_estimator(kind: str, fs: FeatureSet, n: int, seed: int, max_iter: int, **extra):
    if kind == "ridge":
        est = RidgeCV(alphas=np.logspace(-2, 3, 12))
    else:
        mask = [False] * len(fs.numeric) + [True] * len(fs.categorical)
        est = HistGradientBoostingRegressor(
            max_depth=3,
            learning_rate=0.05,
            max_iter=max_iter,
            min_samples_leaf=max(5, n // 20),
            l2_regularization=1.0,
            early_stopping=False,
            categorical_features=mask if any(mask) else None,
            random_state=seed,
            **extra,
        )
    return Pipeline([("pre", _preprocessor(fs, kind)), ("est", est)])


@dataclass
class Fitted:
    """One fitted candidate; predicts (p10, p50, p90) in RON/m3 (sorted)."""

    kind: str
    fs: FeatureSet
    models: dict[str, Pipeline] = field(default_factory=dict)
    const: tuple[float, float, float] | None = None  # baseline, log scale
    offsets: tuple[float, float] | None = None  # ridge: log residual quantiles (lo, hi)

    def predict_log(self, X: pd.DataFrame) -> np.ndarray:
        n = len(X)
        if self.kind == "baseline_median":
            return np.tile(np.array(self.const), (n, 1))
        mid = self.models["p50"].predict(X)
        if self.kind == "ridge":
            lo_o, hi_o = self.offsets if self.offsets else (0.0, 0.0)
            lo, hi = mid + lo_o, mid + hi_o
        else:
            lo, hi = self.models["p10"].predict(X), self.models["p90"].predict(X)
        return np.sort(np.column_stack([lo, mid, hi]), axis=1)

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        return np.exp(self.predict_log(X))


def fit_candidate(
    kind: str,
    X: pd.DataFrame,
    y: np.ndarray,
    w: np.ndarray,
    fs: FeatureSet,
    seed: int,
    max_iter: int = 300,
    offsets: tuple[float, float] | None = None,
) -> Fitted:
    """Fit one candidate on log(y)."""
    ly = np.log(y)
    f = Fitted(kind, fs, offsets=offsets)
    if kind == "baseline_median":
        f.const = tuple(_wquantile(ly, w, q) for q in QUANTILES)
    elif kind == "ridge":
        f.models["p50"] = _make_estimator("ridge", fs, len(y), seed, max_iter).fit(
            X, ly, est__sample_weight=w
        )
    elif kind == "hgb":
        for name, q in zip(("p10", "p50", "p90"), QUANTILES, strict=True):
            extra = {"loss": "quantile", "quantile": q} if name != "p50" else {}
            f.models[name] = _make_estimator("hgb", fs, len(y), seed, max_iter, **extra).fit(
                X, ly, est__sample_weight=w
            )
    else:
        raise ValueError(f"unknown candidate {kind}")
    return f


# --- the stored model ----------------------------------------------------------------------------


class CostModel:
    """Fitted model + training ranges, medians and metadata. Persisted with joblib."""

    def __init__(self, task: str, fitted: Fitted, ranges: dict, medians: dict, categories: dict):
        self.task = task
        self.fitted = fitted
        self.fs = fitted.fs
        self.ranges = ranges  # numeric feature -> [p1, p99]
        self.medians = medians  # feature -> training median (numeric) / mode (categorical)
        self.categories = categories  # categorical feature -> values seen in training

    @classmethod
    def build(cls, task: str, fitted: Fitted, X: pd.DataFrame) -> CostModel:
        ranges, medians, cats = {}, {}, {}
        for c in fitted.fs.numeric:
            v = X[c].dropna().to_numpy()
            if v.size:
                ranges[c] = [float(np.percentile(v, 1)), float(np.percentile(v, 99))]
                medians[c] = float(np.median(v))
        for c in fitted.fs.categorical:
            v = X[c].dropna()
            cats[c] = sorted(set(v))
            if len(v):
                medians[c] = str(v.mode().iloc[0])
        return cls(task, fitted, ranges, medians, cats)

    def predict_quantiles(self, X: pd.DataFrame) -> pd.DataFrame:
        return pd.DataFrame(self.fitted.predict(X), columns=["p10", "p50", "p90"])

    def drivers(self, row: pd.DataFrame, top: int = 5) -> list[dict]:
        """P50(row) - P50(row with the feature at its training median), top by |impact|."""
        assert len(row) == 1
        base = float(self.fitted.predict(row)[0, 1])
        cols = [c for c in self.fs.all if c in self.medians and not pd.isna(row[c].iloc[0])]
        if not cols:
            return []
        abl = pd.concat([row] * len(cols), ignore_index=True)
        for i, c in enumerate(cols):
            abl.loc[i, c] = self.medians[c]
        p50 = self.fitted.predict(abl)[:, 1]
        out = [
            {"feature": c, "label": feature_label(c), "impact": float(base - p)}
            for c, p in zip(cols, p50, strict=True)
        ]
        out.sort(key=lambda d: abs(d["impact"]), reverse=True)
        return out[:top]

    def out_of_range(self, row: pd.DataFrame) -> list[str]:
        """Features outside the training p1-p99 range (or an unseen category)."""
        bad = []
        for c, (lo, hi) in self.ranges.items():
            v = row[c].iloc[0]
            if not pd.isna(v) and (v < lo or v > hi):
                bad.append(c)
        for c, seen in self.categories.items():
            v = row[c].iloc[0]
            if not pd.isna(v) and v not in seen:
                bad.append(c)
        return bad

    def save(self, path) -> None:
        joblib.dump(self, path)

    @staticmethod
    def load(path) -> CostModel:
        return joblib.load(path)

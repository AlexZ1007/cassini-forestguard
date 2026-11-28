"""Train and evaluate the exploitation-cost model on synthetic data (plan step S2).

Usage:
    python train_cost_model.py --data <dir with train.parquet/eval.parquet> \
        --target target_exploitation --out <models dir> \
        [--reports D:\\Projects\\ForestGuard\\reports] [--real observations_all.parquet]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.base import BaseEstimator, RegressorMixin, clone
from sklearn.compose import ColumnTransformer, TransformedTargetRegressor
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import Ridge
from sklearn.metrics import (
    mean_absolute_error,
    mean_squared_error,
    median_absolute_error,
    r2_score,
)
from sklearn.model_selection import PredefinedSplit
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, OrdinalEncoder, StandardScaler

VERSION = "syn-v1"
RANDOM_STATE = 42

CAT_FEATURES = ["ds_key", "harvest_type", "dominant_species", "extraction_method_planned"]
NUM_FEATURES = [
    "harvest_year", "apv_area_ha", "volume_gross_m3", "volume_net_m3",
    "volume_per_ha_m3", "mean_tree_volume_m3", "share_resinous", "share_beech",
    "share_oak", "share_other_hardwood", "share_softwood_broadleaf",
    "extraction_distance_m", "skidding_distance_class_m", "min_wage_ron",
    "agg_elev_mean", "agg_slope_mean", "agg_slope_p90", "agg_slope_pct_gt_30",
    "agg_tri_mean", "agg_northness_mean",
]
FEATURES = CAT_FEATURES + NUM_FEATURES

LEAKAGE = ["contract_value_total_ron", "vmt_lei_m3", "apv_price_lei_m3"]
FORBIDDEN = set(LEAKAGE) | {
    "os_key", "group_os", "target_exploitation", "target_transport",
    "target_exploitation_noiseless", "exploit_cost_ron_m3_nominal",
    "exploit_cost_ron_m3_real", "transport_cost_ron_m3_real",
}
NOISELESS = "target_exploitation_noiseless"
REAL_TRUTH = "exploit_cost_ron_m3_fisa"


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
def check_no_leakage(features: list[str]) -> None:
    bad = sorted(set(features) & FORBIDDEN)
    if bad:
        raise SystemExit(f"ERROR: forbidden/leakage columns in FEATURES: {bad}")
    if len(set(features)) != len(features):
        raise SystemExit("ERROR: duplicate columns in FEATURES")


def feature_frame(df: pd.DataFrame) -> pd.DataFrame:
    """Contract feature frame; missing columns become NaN."""
    out = pd.DataFrame(index=df.index)
    for c in CAT_FEATURES:
        if c in df.columns:
            s = df[c].astype("object")
            out[c] = s.where(s.notna(), np.nan).map(lambda v: v if pd.isna(v) else str(v))
        else:
            out[c] = np.nan
        out[c] = out[c].astype("object")
    for c in NUM_FEATURES:
        out[c] = pd.to_numeric(df[c], errors="coerce").astype(float) if c in df.columns else np.nan
    return out[FEATURES]


def metrics(y_true, y_pred) -> dict:
    y_true = np.asarray(y_true, float)
    y_pred = np.asarray(y_pred, float)
    return {
        "n": int(len(y_true)),
        "MAE": float(mean_absolute_error(y_true, y_pred)),
        "RMSE": float(np.sqrt(mean_squared_error(y_true, y_pred))),
        "MAPE_pct": float(np.mean(np.abs(y_true - y_pred) / np.abs(y_true)) * 100),
        "R2": float(r2_score(y_true, y_pred)),
        "median_AE": float(median_absolute_error(y_true, y_pred)),
    }


def log_target(est):
    return TransformedTargetRegressor(regressor=est, func=np.log, inverse_func=np.exp,
                                      check_inverse=False)


def make_hgb(params: dict | None = None) -> Pipeline:
    params = dict(params or {})
    enc = OrdinalEncoder(handle_unknown="use_encoded_value", unknown_value=np.nan,
                         encoded_missing_value=np.nan)
    pre = ColumnTransformer(
        [("cat", enc, CAT_FEATURES), ("num", "passthrough", NUM_FEATURES)],
        verbose_feature_names_out=False,
    )
    hgb = HistGradientBoostingRegressor(
        categorical_features=list(range(len(CAT_FEATURES))),
        random_state=RANDOM_STATE, **params,
    )
    return Pipeline([("pre", pre), ("model", log_target(hgb))])


def make_ridge() -> Pipeline:
    cat = Pipeline([
        ("imp", SimpleImputer(strategy="constant", fill_value="missing")),
        ("oh", OneHotEncoder(handle_unknown="ignore")),
    ])
    num = Pipeline([
        ("imp", SimpleImputer(strategy="median", keep_empty_features=True)),
        ("sc", StandardScaler()),
    ])
    pre = ColumnTransformer([("cat", cat, CAT_FEATURES), ("num", num, NUM_FEATURES)])
    return Pipeline([("pre", pre), ("model", log_target(Ridge(alpha=1.0)))])


class MedianBaseline(BaseEstimator, RegressorMixin):
    """Global median, or median per group column when `by` is set."""

    def __init__(self, by=None):
        self.by = by

    def fit(self, X, y):
        y = pd.Series(np.asarray(y, float), index=X.index)
        self.global_ = float(y.median())
        self.map_ = y.groupby(X[self.by]).median().to_dict() if self.by else {}
        return self

    def predict(self, X):
        if not self.by:
            return np.full(len(X), self.global_)
        return X[self.by].map(self.map_).fillna(self.global_).to_numpy(float)


def cv_scores(est, X, y, splitter) -> dict:
    maes, rmses = [], []
    for tr, va in splitter.split(X, y):
        m = clone(est).fit(X.iloc[tr], y.iloc[tr])
        p = m.predict(X.iloc[va])
        maes.append(mean_absolute_error(y.iloc[va], p))
        rmses.append(np.sqrt(mean_squared_error(y.iloc[va], p)))
    return {
        "MAE_mean": float(np.mean(maes)), "MAE_sd": float(np.std(maes, ddof=1)),
        "RMSE_mean": float(np.mean(rmses)), "RMSE_sd": float(np.std(rmses, ddof=1)),
        "MAE_folds": [float(v) for v in maes],
    }


def param_candidates(n: int = 20) -> list[dict]:
    rng = np.random.RandomState(RANDOM_STATE)
    grid = []
    for loss in ["squared_error", "absolute_error"]:
        for lr in [0.03, 0.06, 0.1]:
            for leaf in [4, 8, 16]:
                for msl in [10, 20, 40]:
                    grid.append({
                        "loss": loss, "learning_rate": lr, "max_leaf_nodes": leaf,
                        "min_samples_leaf": msl,
                        "max_iter": {0.03: 300, 0.06: 200, 0.1: 150}[lr],
                        "l2_regularization": 1.0,
                    })
    idx = rng.permutation(len(grid))[:n]
    return [grid[i] for i in sorted(idx)]


def md_table(df: pd.DataFrame, floatfmt="{:.3f}") -> str:
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "|".join(["---"] * len(cols)) + "|"]
    for _, r in df.iterrows():
        cells = []
        for v in r:
            if isinstance(v, (float, np.floating)):
                cells.append("" if pd.isna(v) else floatfmt.format(v))
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def residual_table(df: pd.DataFrame, key: str) -> pd.DataFrame:
    g = df.groupby(key, dropna=False, observed=True)
    out = g.apply(lambda d: pd.Series({
        "n": len(d),
        "MAE": np.mean(np.abs(d["y"] - d["pred"])),
        "bias": np.mean(d["pred"] - d["y"]),
        "bias_pct": np.mean((d["pred"] - d["y"]) / d["y"]) * 100,
    }), include_groups=False).reset_index()
    out["n"] = out["n"].astype(int)
    return out


# ----------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--data", required=True, help="dir with train.parquet and eval.parquet")
    ap.add_argument("--target", default="target_exploitation")
    ap.add_argument("--out", required=True, help="models output dir")
    ap.add_argument("--reports", default=r"D:\Projects\ForestGuard\reports")
    ap.add_argument("--real", default=None, help="observations_all.parquet (optional)")
    args = ap.parse_args()

    check_no_leakage(FEATURES)

    data_dir, out_dir, rep_dir = Path(args.data), Path(args.out), Path(args.reports)
    out_dir.mkdir(parents=True, exist_ok=True)
    rep_dir.mkdir(parents=True, exist_ok=True)

    train = pd.read_parquet(data_dir / "train.parquet")
    evl = pd.read_parquet(data_dir / "eval.parquet")
    target = args.target
    for name, d in (("train", train), ("eval", evl)):
        miss = [c for c in [target, NOISELESS] if c not in d.columns]
        if name == "eval" and miss:
            raise SystemExit(f"ERROR: eval is missing {miss}")
        if name == "train" and target not in d.columns:
            raise SystemExit(f"ERROR: train is missing {target}")
    if "cv_fold" not in train.columns:
        raise SystemExit("ERROR: train.parquet has no cv_fold column")
    if target in FEATURES:
        raise SystemExit("ERROR: target in FEATURES")

    train = train[train[target].notna()].reset_index(drop=True)
    evl = evl[evl[target].notna()].reset_index(drop=True)
    if (train[target] <= 0).any():
        raise SystemExit("ERROR: non-positive target values (log transform impossible)")
    if "split" in evl.columns and not (evl["split"] == "test").all():
        print("WARN: eval.parquet has rows whose split != 'test'", file=sys.stderr)
    if "os_key" in train.columns and "os_key" in evl.columns:
        overlap = set(train["os_key"]) & set(evl["os_key"])
        if overlap:
            raise SystemExit(f"ERROR: {len(overlap)} os_key in both train and eval")

    Xtr, ytr = feature_frame(train), train[target].astype(float)
    Xev, yev = feature_frame(evl), evl[target].astype(float)
    folds = train["cv_fold"].to_numpy()
    splitter = PredefinedSplit(folds)
    n_folds = splitter.get_n_splits()
    print(f"train {len(Xtr)} rows, eval {len(Xev)} rows, {n_folds} CV folds, "
          f"{len(FEATURES)} features")

    # ---- hyperparameter search (train only, predefined grouped folds) ----
    cands = param_candidates(20)
    search = []
    for i, p in enumerate(cands):
        s = cv_scores(make_hgb(p), Xtr, ytr, splitter)
        search.append({"params": p, **s})
        print(f"  [{i + 1:2d}/{len(cands)}] CV MAE {s['MAE_mean']:.2f} +/- {s['MAE_sd']:.2f}  {p}")
    best = min(search, key=lambda r: r["MAE_mean"])
    best_params = best["params"]
    print("best:", best_params, f"CV MAE {best['MAE_mean']:.2f}")

    # ---- baselines: CV + eval ----
    base_est = {
        "global_median": MedianBaseline(by=None),
        "median_per_harvest_type": MedianBaseline(by="harvest_type"),
        "ridge": make_ridge(),
    }
    baselines = {}
    for name, est in base_est.items():
        cv = cv_scores(est, Xtr, ytr, splitter)
        fitted = clone(est).fit(Xtr, ytr)
        baselines[name] = {"cv": cv, "eval": metrics(yev, fitted.predict(Xev))}

    # ---- final model, single evaluation on eval ----
    final = make_hgb(best_params).fit(Xtr, ytr)
    pred = final.predict(Xev)
    model_eval = metrics(yev, pred)
    model_cv = {k: v for k, v in best.items() if k != "params"}
    noise_ceiling = None
    if NOISELESS in evl.columns:
        noise_ceiling = metrics(yev, evl[NOISELESS].astype(float))

    # ---- permutation importances on eval ----
    pi = permutation_importance(final, Xev, yev, scoring="neg_mean_absolute_error",
                                n_repeats=10, random_state=RANDOM_STATE)
    imp = (pd.DataFrame({"feature": FEATURES, "MAE_increase": pi.importances_mean,
                         "sd": pi.importances_std})
           .sort_values("MAE_increase", ascending=False).head(15).reset_index(drop=True))

    # ---- residuals ----
    res = pd.DataFrame({"y": yev.to_numpy(), "pred": pred})
    res["harvest_type"] = evl["harvest_type"].astype(object).fillna("missing").to_numpy() \
        if "harvest_type" in evl.columns else "missing"
    slope = pd.to_numeric(evl["agg_slope_mean"], errors="coerce") \
        if "agg_slope_mean" in evl.columns else pd.Series(np.nan, index=evl.index)
    sc = pd.cut(slope, [0, 10, 20, 30, np.inf], right=False,
                labels=["0-10", "10-20", "20-30", "30+"]).astype(object)
    res["slope_class"] = sc.fillna("missing").to_numpy()
    res_ht = residual_table(res, "harvest_type")
    res_sl = residual_table(res, "slope_class")

    # ---- real-data check ----
    real = None
    if args.real:
        rdf = pd.read_parquet(args.real)
        if REAL_TRUTH not in rdf.columns:
            real = {"error": f"{REAL_TRUTH} not in {args.real}"}
        else:
            truth = pd.to_numeric(rdf[REAL_TRUTH], errors="coerce")
            sel = rdf[(truth >= 20) & (truth <= 400)]
            if len(sel) == 0:
                real = {"error": "no rows with fisa cost in [20,400]"}
            else:
                Xr = feature_frame(sel)
                pr = final.predict(Xr)
                yr = pd.to_numeric(sel[REAL_TRUTH]).to_numpy(float)
                real = {
                    "n": int(len(sel)),
                    "MAE": float(np.mean(np.abs(pr - yr))),
                    "mean_bias_pred_minus_true": float(np.mean(pr - yr)),
                    "median_prediction": float(np.median(pr)),
                    "median_truth": float(np.median(yr)),
                    "features_present_in_real": [c for c in FEATURES if c in rdf.columns],
                    "features_all_null_in_real_rows": [c for c in FEATURES if Xr[c].isna().all()],
                    "note": "ROUGH check only: real rows lack most features, "
                            "fisa cost is a different measurement than the synthetic target.",
                }

    # ---- save model ----
    model_path = out_dir / f"cost_exploit_{VERSION}.joblib"
    joblib.dump({
        "model": final, "features": FEATURES, "target": target,
        "data_dir": str(data_dir), "sklearn_version": sklearn.__version__,
        "best_params": best_params, "data_version": VERSION,
    }, model_path)

    # ---- JSON report ----
    report = {
        "version": VERSION, "target": target, "data_dir": str(data_dir),
        "sklearn_version": sklearn.__version__,
        "n_train": int(len(Xtr)), "n_eval": int(len(Xev)),
        "features": FEATURES, "best_params": best_params,
        "search": search, "model_cv": model_cv, "model_eval": model_eval,
        "baselines": baselines, "noise_ceiling_eval": noise_ceiling,
        "permutation_importance_top15": imp.to_dict("records"),
        "residuals_by_harvest_type": res_ht.to_dict("records"),
        "residuals_by_slope_class": res_sl.to_dict("records"),
        "real_check_rough": real,
    }
    (rep_dir / f"eval_{VERSION}.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")

    # ---- Markdown report ----
    rows = []
    for name, m in [("HGB (final)", model_eval)] + \
                   [(k, v["eval"]) for k, v in baselines.items()]:
        rows.append({"model": name, **{k: m[k] for k in
                     ["MAE", "RMSE", "MAPE_pct", "R2", "median_AE"]}})
    if noise_ceiling:
        rows.append({"model": "noise ceiling (noiseless vs target)",
                     **{k: noise_ceiling[k] for k in ["MAE", "RMSE", "MAPE_pct", "R2", "median_AE"]}})
    cvrows = [{"model": "HGB (best params)", "MAE_cv": f"{model_cv['MAE_mean']:.3f} +/- {model_cv['MAE_sd']:.3f}",
               "RMSE_cv": f"{model_cv['RMSE_mean']:.3f} +/- {model_cv['RMSE_sd']:.3f}"}]
    for k, v in baselines.items():
        c = v["cv"]
        cvrows.append({"model": k, "MAE_cv": f"{c['MAE_mean']:.3f} +/- {c['MAE_sd']:.3f}",
                       "RMSE_cv": f"{c['RMSE_mean']:.3f} +/- {c['RMSE_sd']:.3f}"})
    srows = pd.DataFrame([{**{k: v for k, v in r["params"].items()},
                           "MAE_cv": r["MAE_mean"], "sd": r["MAE_sd"]} for r in search]) \
        .sort_values("MAE_cv").reset_index(drop=True)

    md = [
        f"# Exploitation-cost model evaluation ({VERSION})", "",
        f"Target `{target}` (log-transformed for fitting). Data: `{data_dir}`. "
        f"scikit-learn {sklearn.__version__}. Train {len(Xtr)} rows, eval {len(Xev)} rows "
        f"(district-grouped split).", "",
        "Scores on synthetic data measure whether the pipeline works, not real-world accuracy.", "",
        "## Eval-set metrics (evaluated once)", "", md_table(pd.DataFrame(rows)), "",
        f"## {n_folds}-fold grouped CV on train (predefined `cv_fold`)", "",
        md_table(pd.DataFrame(cvrows)), "",
        f"Best params: `{json.dumps(best_params)}`", "",
        f"### Search ({len(search)} settings, sorted by CV MAE)", "", md_table(srows), "",
        "## Top-15 permutation importances (eval, MAE increase)", "", md_table(imp, "{:.4f}"), "",
        "## Residuals by harvest type (eval)", "", md_table(res_ht), "",
        "## Residuals by slope class (agg_slope_mean, eval)", "", md_table(res_sl), "",
        "## Real-data check (ROUGH, not a reliable score)", "",
    ]
    if real is None:
        md.append("Not run (no `--real` given).")
    elif "error" in real:
        md.append(f"Not run: {real['error']}")
    else:
        md += [
            f"Rows with `{REAL_TRUTH}` in [20, 400]: **n = {real['n']}**. Most contract features "
            "are missing in the real rows (set to NaN) and the fisa cost is a different "
            "measurement from the synthetic target, so treat this as a sanity check only.", "",
            md_table(pd.DataFrame([{
                "n": real["n"], "MAE": real["MAE"],
                "mean bias (pred - true)": real["mean_bias_pred_minus_true"],
                "median prediction": real["median_prediction"],
                "median truth": real["median_truth"]}])), "",
            "Features all-null in these rows: " + (", ".join(f"`{c}`" for c in
             real["features_all_null_in_real_rows"]) or "none"),
        ]
    (rep_dir / f"eval_{VERSION}.md").write_text("\n".join(md) + "\n", encoding="utf-8")

    # ---- plot ----
    png = rep_dir / f"eval_{VERSION}_pred_vs_true.png"
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, ax = plt.subplots(figsize=(6, 6))
        ax.scatter(yev, pred, s=14, alpha=0.6)
        lo, hi = float(min(yev.min(), pred.min())), float(max(yev.max(), pred.max()))
        ax.plot([lo, hi], [lo, hi], "k--", lw=1)
        ax.set_xlabel(f"true {target}")
        ax.set_ylabel("predicted")
        ax.set_title(f"Eval: MAE {model_eval['MAE']:.1f}, R2 {model_eval['R2']:.2f}")
        fig.tight_layout()
        fig.savefig(png, dpi=130)
        plt.close(fig)
    except ImportError:
        print("matplotlib not installed: skipping PNG", file=sys.stderr)

    print("\nEval metrics:")
    print(json.dumps(model_eval, indent=2))
    print("Noise ceiling:", json.dumps(noise_ceiling))
    print("Baselines (eval MAE):", {k: round(v["eval"]["MAE"], 3) for k, v in baselines.items()})
    print("Wrote", model_path, rep_dir / f"eval_{VERSION}.json", rep_dir / f"eval_{VERSION}.md", png)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

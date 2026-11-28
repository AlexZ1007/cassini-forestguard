"""Metrics, plots and the human-readable report; also re-scores a stored model on another export."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from forestguard.costmodel import features as feats  # noqa: E402
from forestguard.costmodel.config import CostModelConfig  # noqa: E402
from forestguard.costmodel.model import CostModel  # noqa: E402

PLOT_TITLES = {
    "predicted_vs_actual_cv": "Predicted vs actual (grouped CV, out-of-fold)",
    "predicted_vs_actual_test": "Predicted vs actual (held-out test)",
    "residuals_vs_predicted": "Residuals vs predicted",
    "feature_importance": "Permutation feature importance",
    "interval_calibration": "Quantile calibration (P10 / P50 / P90)",
    "error_by_ds_code": "MAE by forest directorate (ds_code)",
}


# --- metrics -------------------------------------------------------------------------------------


def regression_metrics(
    y: np.ndarray, lo: np.ndarray, mid: np.ndarray, hi: np.ndarray, w: np.ndarray | None = None
) -> dict:
    """MAE, RMSE, MAPE, median APE, R2 on P50; P10-P90 coverage and mean width."""
    y, lo, mid, hi = (np.asarray(a, dtype=float) for a in (y, lo, mid, hi))
    n = len(y)
    if n == 0:
        return {"n": 0}
    err = mid - y
    ape = np.abs(err) / np.abs(y)
    ss_tot = float(((y - y.mean()) ** 2).sum())
    return {
        "n": n,
        "mae": float(np.abs(err).mean()),
        "rmse": float(np.sqrt((err**2).mean())),
        "mape": float(ape.mean() * 100),
        "median_ape": float(np.median(ape) * 100),
        "r2": float(1 - (err**2).sum() / ss_tot) if n > 1 and ss_tot > 0 else None,
        "coverage_p10_p90": float(((y >= lo) & (y <= hi)).mean()),
        "mean_interval_width": float((hi - lo).mean()),
    }


def improvement_pct(mae: float | None, baseline_mae: float | None) -> float | None:
    if mae is None or not baseline_mae:
        return None
    return float((baseline_mae - mae) / baseline_mae * 100)


def breakdown(pred: pd.DataFrame, col: str) -> dict:
    """MAE (RON/m3) and row count per value of ``col``."""
    if col not in pred or pred.empty:
        return {}
    out = {}
    for k, g in pred.groupby(pred[col].astype("object").where(pred[col].notna(), "missing")):
        out[str(k)] = {"n": len(g), "mae": float((g["p50"] - g["target"]).abs().mean())}
    return out


def permutation_importance(
    model: CostModel, X: pd.DataFrame, y: np.ndarray, seed: int, repeats: int = 5
) -> list[dict]:
    """MAE increase (RON/m3) when one feature is shuffled; deterministic for a given seed."""
    rng = np.random.default_rng(seed)
    base = float(np.abs(model.fitted.predict(X)[:, 1] - y).mean())
    out = []
    for c in model.fs.all:
        deltas = []
        for _ in range(repeats):
            Xp = X.copy()
            Xp[c] = Xp[c].to_numpy()[rng.permutation(len(Xp))]
            deltas.append(float(np.abs(model.fitted.predict(Xp)[:, 1] - y).mean()) - base)
        out.append({"feature": c, "importance": float(np.mean(deltas))})
    out.sort(key=lambda d: d["importance"], reverse=True)
    return out


# --- plots ---------------------------------------------------------------------------------------


def _save(fig, path: Path) -> None:
    fig.tight_layout()
    fig.savefig(path, dpi=110)
    plt.close(fig)


def _scatter(pred: pd.DataFrame, title: str, path: Path) -> None:
    fig, ax = plt.subplots(figsize=(5.5, 5))
    ax.errorbar(
        pred["target"],
        pred["p50"],
        yerr=[pred["p50"] - pred["p10"], pred["p90"] - pred["p50"]],
        fmt="o",
        ms=3,
        alpha=0.5,
        elinewidth=0.6,
    )
    lim = [
        min(pred["target"].min(), pred["p10"].min()),
        max(pred["target"].max(), pred["p90"].max()),
    ]
    ax.plot(lim, lim, "k--", lw=1)
    ax.set(xlabel="Actual (RON/m3)", ylabel="Predicted P50 (RON/m3), bars P10-P90", title=title)
    _save(fig, path)


def make_plots(
    out: Path,
    preds: dict[str, pd.DataFrame],
    importance: list[dict] | None = None,
) -> list[str]:
    """Write the PNG plots that have data; returns the plot names (no extension)."""
    out.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    for key, name in (("cv", "predicted_vs_actual_cv"), ("test", "predicted_vs_actual_test")):
        p = preds.get(key)
        if p is not None and len(p):
            _scatter(p, PLOT_TITLES[name], out / f"{name}.png")
            names.append(name)
    main = (
        preds.get("test")
        if preds.get("test") is not None and len(preds["test"])
        else preds.get("cv")
    )
    if main is not None and len(main):
        fig, ax = plt.subplots(figsize=(5.5, 4))
        ax.scatter(main["p50"], main["target"] - main["p50"], s=10, alpha=0.6)
        ax.axhline(0, color="k", lw=1)
        ax.set(xlabel="Predicted P50 (RON/m3)", ylabel="Residual (actual - predicted)")
        ax.set_title(PLOT_TITLES["residuals_vs_predicted"])
        _save(fig, out / "residuals_vs_predicted.png")
        names.append("residuals_vs_predicted")

        fig, ax = plt.subplots(figsize=(5, 4))
        nominal = [0.1, 0.5, 0.9]
        empirical = [float((main["target"] <= main[c]).mean()) for c in ("p10", "p50", "p90")]
        ax.plot([0, 1], [0, 1], "k--", lw=1)
        ax.plot(nominal, empirical, "o-")
        ax.set(xlabel="Nominal quantile", ylabel="Share of actuals below prediction", xlim=(0, 1))
        ax.set_title(PLOT_TITLES["interval_calibration"])
        _save(fig, out / "interval_calibration.png")
        names.append("interval_calibration")

        if "ds_code" in main:
            bd = breakdown(main, "ds_code")
            if bd:
                fig, ax = plt.subplots(figsize=(6, 4))
                ax.bar(list(bd), [v["mae"] for v in bd.values()])
                ax.set(
                    xlabel="ds_code", ylabel="MAE (RON/m3)", title=PLOT_TITLES["error_by_ds_code"]
                )
                _save(fig, out / "error_by_ds_code.png")
                names.append("error_by_ds_code")
    if importance:
        top = importance[:15][::-1]
        fig, ax = plt.subplots(figsize=(6, 0.3 * len(top) + 1.5))
        ax.barh([d["feature"] for d in top], [d["importance"] for d in top])
        ax.set(
            xlabel="MAE increase when shuffled (RON/m3)", title=PLOT_TITLES["feature_importance"]
        )
        _save(fig, out / "feature_importance.png")
        names.append("feature_importance")
    return names


# --- report --------------------------------------------------------------------------------------


def _fmt(v, nd=2, pct=False):
    if v is None:
        return "n/a"
    return f"{v * 100:.0f} %" if pct else f"{v:.{nd}f}"


def _metric_row(label: str, m: dict | None) -> str:
    if not m or not m.get("n"):
        return f"| {label} | 0 | n/a | n/a | n/a | n/a | n/a | n/a |"
    return (
        f"| {label} | {m['n']} | {_fmt(m['mae'])} | {_fmt(m['rmse'])} | {_fmt(m['mape'], 1)} % | "
        f"{_fmt(m['r2'], 3)} | {_fmt(m['coverage_p10_p90'], pct=True)} | "
        f"{_fmt(m['mean_interval_width'])} |"
    )


def render_report(card: dict, metrics: dict, plots: list[str], plots_prefix: str = "plots") -> str:
    lines = [f"# Cost model {card['model_id']}", ""]
    if metrics.get("insufficient_data"):
        lines += [
            "> **WARNING: INSUFFICIENT DATA.** " + "; ".join(card.get("warnings", [])),
            "> This model was trained with --force and must not be used for decisions.",
            "",
        ]
    lines += [
        f"- Task: `{card['task']}` (RON/m3, base-year RON)",
        f"- Dataset: `{card['dataset_version']}`; rows: train {card['n_train']}, "
        f"test {card['n_test']}",
        f"- Selected candidate: `{metrics['selected']}`",
        f"- Created: {card['created_at']}",
        "",
        "## Headline metrics",
        "",
        "| Set | n | MAE | RMSE | MAPE | R2 | P10-P90 coverage | Mean width |",
        "|---|---|---|---|---|---|---|---|",
        _metric_row("CV (out-of-fold)", metrics.get("cv")),
        _metric_row("Test (held out)", metrics.get("test")),
        "",
    ]
    imp = metrics.get("improvement_vs_baseline_pct", {})
    lines += [
        f"MAE improvement over baseline_median: CV {_fmt(imp.get('cv'), 1)} %, "
        f"test {_fmt(imp.get('test'), 1)} %.",
        "",
        "## Candidates (grouped CV)",
        "",
        "| Candidate | MAE mean | MAE std | R2 mean | Coverage |",
        "|---|---|---|---|---|",
    ]
    for k, c in metrics.get("candidates", {}).items():
        if c.get("error"):
            lines.append(f"| {k} | failed: {c['error']} | | | |")
            continue
        lines.append(
            f"| {k} | {_fmt(c['mae_mean'])} | {_fmt(c['mae_std'])} | {_fmt(c.get('r2_mean'), 3)} | "
            f"{_fmt(c['pooled'].get('coverage_p10_p90'), pct=True)} |"
        )
    lines += ["", "## MAE breakdown", ""]
    for col in ("ds_code", "harvest_year"):
        bd = metrics.get("breakdown", {}).get(col)
        if bd:
            lines += [f"**By {col}**", "", "| Value | n | MAE |", "|---|---|---|"]
            lines += [f"| {k} | {v['n']} | {v['mae']:.2f} |" for k, v in bd.items()]
            lines.append("")
    if metrics.get("feature_importance"):
        lines += ["## Top features (permutation importance)", ""]
        lines += [
            f"- `{d['feature']}`: {d['importance']:.3f}" for d in metrics["feature_importance"][:10]
        ]
        lines.append("")
    if plots:
        lines += ["## Plots", ""]
        lines += [f"![{PLOT_TITLES.get(p, p)}]({plots_prefix}/{p}.png)" for p in plots]
        lines.append("")
    return "\n".join(lines)


# --- re-scoring a stored model on another export -------------------------------------------------


def evaluate_model(
    model_dir: Path,
    cfg: CostModelConfig,
    dataset: str | None = None,
    split: str = "test",
) -> dict:
    """Score a stored model on ``dataset`` (default: its own); writes ``evaluations/<dataset>/``."""
    from forestguard.costmodel.train import load_training_table, resolve_dataset

    card = json.loads((model_dir / "model_card.json").read_text(encoding="utf-8"))
    model = CostModel.load(model_dir / "model.joblib")
    version, ddir = resolve_dataset(cfg, dataset or card["dataset_version"])
    df, _schema = load_training_table(ddir, card["task"])
    if split != "all":
        df = df[df["split"] == split]
    X = feats.build_frame(df, model.fs)
    y = df["target"].to_numpy(dtype=float)
    q = model.predict_quantiles(X)
    pred = pd.DataFrame(
        {
            "obs_id": df["obs_id"].to_numpy(),
            "target": y,
            "p10": q["p10"],
            "p50": q["p50"],
            "p90": q["p90"],
            "ds_code": df["ds_code"].to_numpy() if "ds_code" in df else None,
            "harvest_year": df["harvest_year"].to_numpy() if "harvest_year" in df else None,
        }
    )
    m = regression_metrics(y, pred["p10"], pred["p50"], pred["p90"])
    base = card.get("baseline", {}).get("p50")
    base_mae = float(np.abs(y - base).mean()) if base is not None and len(y) else None
    metrics = {
        "model_id": card["model_id"],
        "dataset_version": version,
        "split": split,
        "scores": m,
        "baseline_mae": base_mae,
        "improvement_vs_baseline_pct": improvement_pct(m.get("mae"), base_mae),
        "breakdown": {c: breakdown(pred, c) for c in ("ds_code", "harvest_year")},
    }
    out = model_dir / "evaluations" / version
    out.mkdir(parents=True, exist_ok=True)
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    pred.to_parquet(out / "predictions.parquet", index=False)
    plots = make_plots(out / "plots", {"test": pred}) if len(pred) else []
    (out / "REPORT.md").write_text(
        f"# Re-evaluation of {card['model_id']} on {version} (split: {split})\n\n"
        "| Set | n | MAE | RMSE | MAPE | R2 | P10-P90 coverage | Mean width |\n"
        "|---|---|---|---|---|---|---|---|\n"
        + _metric_row(split, m)
        + "\n\nMAE improvement over baseline_median: "
        + f"{_fmt(metrics['improvement_vs_baseline_pct'], 1)} %.\n"
        + "\n".join(f"\n![{p}](plots/{p}.png)" for p in plots)
        + "\n",
        encoding="utf-8",
    )
    metrics["plots"] = plots
    metrics["path"] = str(out)
    return metrics

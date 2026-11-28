"""Export the synthetic cost data (syn-v1) as a cost-model dataset under 60_datasets/<version>/.

    python backend/scripts/export_synthetic_dataset.py [--version syn-v1] [--force]

Writes ``train_exploitation.parquet``, ``train_transport.parquet``, ``schema.json``,
``manifest.json`` and ``DATACARD.md`` (marked SYNTHETIC) in the layout ``forestguard costmodel
train`` expects. The ``LATEST`` pointer is never touched.

Feature policy: only columns the inference path can produce are role ``F`` (terrain ``agg_*``
from TERRAIN_COLS, STAND_FIELDS, and the per-cell ``haul_km``). Leakage columns (vmt, apv price,
contract value), ``target_exploitation_noiseless`` and the ``deflator_*`` columns are not exported
as features. Each task's table only carries the columns relevant to that task, because the
registry restricts features to the columns present in the table.

``haul_km`` (transport distance the generator draws and turns into ``transport_cost``) is not in
the files written by the first generator run. If it is missing, the generator is re-run in memory
with the same seed/calibration and its overlapping columns are asserted identical before the
column is taken from it.
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "backend" / "src"))

import gen_synthetic_costdata as gen  # noqa: E402

SRC = ROOT / "data" / "costdata" / "70_synthetic" / "syn-v1"
DATASETS = ROOT / "data" / "costdata" / "60_datasets"
REAL = DATASETS / "cd-c125283c5f34" / "observations_all.parquet"  # calibration source of syn-v1

TERRAIN = [
    "agg_elev_mean",
    "agg_slope_mean",
    "agg_slope_p90",
    "agg_slope_pct_gt_30",
    "agg_tri_mean",
    "agg_northness_mean",
]
STAND = [
    "volume_per_ha_m3",
    "share_resinous",
    "share_beech",
    "share_oak",
    "share_other_hardwood",
    "share_softwood_broadleaf",
    "dominant_species",
    "extraction_distance_m",
    "skidding_distance_class_m",
    "harvest_year",
]
META = ["obs_id", "split", "cv_fold", "group_os", "train_eligible", "sample_weight_dedup"]

FEATURES = {
    "exploitation": TERRAIN + STAND,
    "transport": ["haul_km"],  # the only driver in the generator's transport formula
}
TARGET_SRC = {"exploitation": "target_exploitation", "transport": "target_transport"}


def load_source(src: Path) -> pd.DataFrame:
    df = pd.read_parquet(src / "synthetic_all.parquet")
    if "haul_km" in df:
        return df
    cfg = json.loads((src / "generator_config.json").read_text(encoding="utf-8"))
    real = gen.load_real(str(REAL)) if cfg.get("calibration_used_real") else None
    regen, _, _ = gen.generate(int(cfg["n"]), int(cfg["seed"]), real)
    regen = regen.set_index("obs_id")
    base = df.set_index("obs_id")
    common = [c for c in base.columns if c in regen.columns]
    for c in common:
        a, b = base[c], regen.loc[base.index, c]
        fill = -9e99 if a.dtype.kind in "fiu" else "<NA>"
        same = bool((a.fillna(fill) == b.fillna(fill)).all())
        if not same:
            raise SystemExit(f"regenerated data differs from {src} in column {c!r}; aborting")
    df["haul_km"] = regen.loc[df["obs_id"], "haul_km"].to_numpy()
    return df


def _ptype(s: pd.Series) -> str:
    if s.dtype == bool:
        return "bool"
    if s.dtype.kind == "i":
        return "int64"
    if s.dtype.kind == "f":
        return "double"
    return "string"


def build_table(df: pd.DataFrame, task: str) -> pd.DataFrame:
    out = df[["obs_id", "split", "cv_fold", "group_os"]].copy()
    out["train_eligible"] = True
    out["sample_weight_dedup"] = 1.0
    out["target"] = df[TARGET_SRC[task]].to_numpy()
    for c in FEATURES[task]:
        out[c] = df[c].to_numpy()
    return out


def schema_for(tables: dict[str, pd.DataFrame]) -> list[dict]:
    cols: dict[str, tuple[str, str]] = {}
    for t in tables.values():
        for c in t.columns:
            role = (
                "F"
                if any(c in v for v in FEATURES.values())
                else ("T" if c == "target" else "M")
            )
            cols[c] = (_ptype(t[c]), role)
    return [{"name": n, "type": t, "role": r} for n, (t, r) in cols.items()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--version", default="syn-v1")
    ap.add_argument("--source", default=str(SRC))
    ap.add_argument("--out-dir", default=str(DATASETS))
    ap.add_argument("--force", action="store_true", help="overwrite an existing export")
    args = ap.parse_args(argv)

    out = Path(args.out_dir) / args.version
    if out.exists() and not args.force:
        print(f"{out} exists; use --force to overwrite", file=sys.stderr)
        return 1
    src = Path(args.source)
    df = load_source(src)
    df["train_eligible"] = True
    tables = {t: build_table(df, t) for t in FEATURES}
    out.mkdir(parents=True, exist_ok=True)
    for t, tbl in tables.items():
        tbl.to_parquet(out / f"train_{t}.parquet", index=False)
    (out / "schema.json").write_text(json.dumps(schema_for(tables), indent=2), encoding="utf-8")
    gcfg = json.loads((src / "generator_config.json").read_text(encoding="utf-8"))
    manifest = {
        "version": args.version,
        "synthetic": True,
        "generator_version": gcfg["generator_version"],
        "generator_seed": gcfg["seed"],
        "source": str(src),
        "code_version": "export_synthetic_dataset-1",
        "dem_version": "glo30-cop30",
        "terrain_version": "t1",
        "row_counts": {f"train_{t}": int(len(v)) for t, v in tables.items()},
        "features": FEATURES,
        "built_at": datetime.now(UTC).isoformat(),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    n_tr = int((df["split"] == "train").sum())
    (out / "DATACARD.md").write_text(
        f"# Dataset {args.version} (SYNTHETIC)\n\n"
        f"**This dataset is synthetic.** It was produced by `backend/scripts/gen_synthetic_costdata.py` "
        f"({gcfg['generator_version']}, seed {gcfg['seed']}) from a known cost formula, calibrated "
        f"to the median of real fisa rows. Models trained on it reflect that formula, not real costs.\n\n"
        f"Exported {manifest['built_at']} by `backend/scripts/export_synthetic_dataset.py`. "
        f"`LATEST` is not changed.\n\n"
        f"| Table | Rows | Features |\n|---|---|---|\n"
        + "\n".join(
            f"| `train_{t}.parquet` | {len(v)} | {', '.join(FEATURES[t])} |" for t, v in tables.items()
        )
        + f"\n\nSplit: {n_tr} train / {len(df) - n_tr} test rows (district-grouped, `cv_fold` 0-4 on train).\n"
        "Targets are real-2025-RON costs (`target_exploitation`, `target_transport`).\n"
        "Left out on purpose: vmt_lei_m3, apv_price_lei_m3, contract_value_total_ron "
        "(leakage), target_exploitation_noiseless, deflator_* columns, and any column the "
        "inference path cannot produce (mean tree volume, harvest type, planned extraction method, "
        "min wage, directorate key).\n",
        encoding="utf-8",
    )
    assert np.isfinite(tables["transport"]["haul_km"]).all()
    print(f"wrote {out}: " + ", ".join(f"{t}={len(v)}" for t, v in tables.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

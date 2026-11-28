"""Synthetic exploitation-cost data generator (syn-v1).

Writes synthetic lots in the ``observations_all`` column layout, with a known
multiplicative cost formula, calibrated against real fisa rows, plus a
district-grouped train/test split.  Uses numpy + pandas only.

    python gen_synthetic_costdata.py --n 1500 --seed 42 \
        --out data/costdata/70_synthetic/syn-v1 --real <observations_all.parquet>

Deterministic for a given seed (stable hashes via hashlib, never ``hash()``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

GENERATOR_VERSION = "syn-v1"
N_DISTRICTS = 60
BASE_YEAR = 2025
MEDIAN_LOW, MEDIAN_HIGH = 130.0, 160.0
DEFAULT_TARGET_MEDIAN = 146.0  # used when no --real file is given

DIRECTORATES = [
    "maramures", "suceava", "bistrita_nasaud", "brasov", "mures", "caras_severin",
]  # fmt: skip
# small multiplicative effect per directorate (fixed, documented)
DS_EFFECT = {
    "maramures": 1.00, "suceava": 0.97, "bistrita_nasaud": 1.03,
    "brasov": 1.05, "mures": 0.98, "caras_severin": 1.04,
}  # fmt: skip

SPECIES = ["resinous", "beech", "oak", "other_hardwood", "softwood_broadleaf"]
SHARE_COLS = [
    "share_resinous", "share_beech", "share_oak", "share_other_hardwood",
    "share_softwood_broadleaf",
]  # fmt: skip
SPECIES_FACTOR = dict(zip(SPECIES, [0.95, 1.00, 1.05, 1.05, 1.00]))

# harvest type: (frequency, base RON/m3 before calibration, median m3/ha, median tree vol m3)
HARVEST_TYPES = {
    "successive": (0.22, 140.0, 250.0, 0.60),
    "progressive": (0.18, 135.0, 200.0, 0.60),
    "selection": (0.08, 160.0, 120.0, 0.45),
    "thinning": (0.22, 165.0, 70.0, 0.25),
    "hygiene": (0.12, 150.0, 90.0, 0.50),
    "accidental": (0.08, 145.0, 130.0, 0.55),
    "clearcut": (0.10, 120.0, 400.0, 1.00),
}

SKID_CLASSES = np.array(
    [150.5, 250.5, 375.5, 625.5, 875.5, 1125.5, 1375.5, 1625.5, 1875.5]
)

# annual minimum gross wage (RON, approximate, January value)
MIN_WAGE = {
    2011: 670, 2012: 700, 2013: 800, 2014: 850, 2015: 975, 2016: 1050,
    2017: 1450, 2018: 1900, 2019: 2080, 2020: 2230, 2021: 2300, 2022: 2550,
    2023: 3000, 2024: 3300, 2025: 4050, 2026: 4325,
}  # fmt: skip

# The pipeline's reference/price_index.csv is empty (targets stay nominal), so a
# documented approximate CPI is used: annual average inflation, Romania (INS,
# rounded; 2025-2026 are rough estimates).  Index is chained and rebased to 2025=100.
CPI_RATES = {
    2012: 0.033, 2013: 0.040, 2014: 0.011, 2015: -0.006, 2016: -0.015,
    2017: 0.013, 2018: 0.046, 2019: 0.038, 2020: 0.026, 2021: 0.050,
    2022: 0.138, 2023: 0.104, 2024: 0.056, 2025: 0.072, 2026: 0.060,
}  # fmt: skip

YEARS = np.arange(2011, 2027)
YEAR_WEIGHTS = np.array([1] * 12 + [4, 8, 10, 5], dtype=float)

COEF = {
    "distance_per_500m": 0.10,
    "slope_per_deg_above_10": 0.012,
    "tree_size_exponent": -0.12,
    "tree_size_ref_m3": 0.5,
    "volume_exponent": -0.06,
    "volume_ref_m3": 150.0,
    "cable_factor": 1.25,
    "noise_sigma": 0.10,
    "outlier_rate": 0.02,
    "outlier_factors": [0.6, 1.6],
    "margin_range": [0.35, 0.45],
    "transport_base_ron_m3": 8.0,
    "transport_rate_ron_m3_km": 0.55,
    "transport_noise_sigma": 0.10,
}

MISSING = {
    "mean_tree_volume_m3": 0.40,
    "extraction_distance_m": 0.30,
    "species_block": 0.20,
    "terrain_block": 0.10,
    "skidding_distance_class_m": 0.10,
    "extraction_method_planned": 0.05,
}

TERRAIN_COLS = [
    "agg_elev_mean", "agg_slope_mean", "agg_slope_p90", "agg_slope_pct_gt_30",
    "agg_tri_mean", "agg_northness_mean",
]  # fmt: skip


def stable_hash(s: str) -> int:
    return int(hashlib.sha256(s.encode("utf-8")).hexdigest()[:8], 16)


def cpi_index() -> dict[int, float]:
    idx = {2011: 100.0}
    for y in range(2012, 2027):
        idx[y] = idx[y - 1] * (1.0 + CPI_RATES[y])
    base = idx[BASE_YEAR]
    return {y: v / base * 100.0 for y, v in idx.items()}


# --------------------------------------------------------------------------- districts


def make_districts(rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    for i in range(N_DISTRICTS):
        elev = rng.uniform(300, 1600)
        slope = np.clip(5 + (elev - 300) / 1300 * 20 + rng.normal(0, 4), 5, 35)
        res = float(np.clip((elev - 600) / 800, 0.02, 0.9))
        oak = float(np.clip((650 - elev) / 500, 0.02, 0.7)) * (1 - res)
        oth, sbl = 0.08, 0.02
        beech = max(1 - res - oak - oth - sbl, 0.02)
        prof = np.array([res, beech, oak, oth, sbl])
        prof = prof / prof.sum()
        rows.append(
            dict(
                os_key=f"syn_os_{i + 1:02d}",
                ds_key=DIRECTORATES[i % len(DIRECTORATES)],
                elev=elev,
                slope=slope,
                **{f"p_{s}": prof[k] for k, s in enumerate(SPECIES)},
            )
        )
    return pd.DataFrame(rows)


def lot_counts(rng: np.random.Generator, n: int) -> np.ndarray:
    counts = rng.poisson(n / N_DISTRICTS, N_DISTRICTS).astype(int)
    counts = np.maximum(counts, 1)
    while counts.sum() != n:
        j = int(rng.integers(0, N_DISTRICTS))
        if counts.sum() > n and counts[j] > 1:
            counts[j] -= 1
        elif counts.sum() < n:
            counts[j] += 1
    return counts


# --------------------------------------------------------------------------- lots


def make_lots(rng: np.random.Generator, n: int, dist: pd.DataFrame) -> pd.DataFrame:
    counts = lot_counts(rng, n)
    d = dist.loc[np.repeat(np.arange(N_DISTRICTS), counts)].reset_index(drop=True)
    cpi = cpi_index()
    ht_names = list(HARVEST_TYPES)

    # species shares
    prof = d[[f"p_{s}" for s in SPECIES]].to_numpy()
    shares = np.vstack([rng.dirichlet(p * 12 + 0.05) for p in prof])
    dom_idx = shares.argmax(axis=1)

    # harvest type
    base_w = np.array([HARVEST_TYPES[t][0] for t in ht_names])
    htype = []
    for k in range(n):
        w = base_w.copy()
        w[ht_names.index("clearcut")] *= 0.2 + 3.0 * shares[k, 0]
        w[ht_names.index("selection")] *= 0.5 + 1.5 * shares[k, 1]
        htype.append(rng.choice(ht_names, p=w / w.sum()))
    htype = np.array(htype)

    area = np.clip(np.exp(rng.normal(np.log(4.0), 0.9, n)), 0.2, 40.0)
    med_vol_ha = np.array([HARVEST_TYPES[t][2] for t in htype])
    vol_ha = np.clip(med_vol_ha * np.exp(rng.normal(0, 0.3, n)), 15, 900)
    vol_gross = area * vol_ha
    vol_net = vol_gross * rng.uniform(0.85, 0.92, n)

    med_tree = np.array([HARVEST_TYPES[t][3] for t in htype])
    sp_tree = 1.0 + 0.3 * shares[:, 0] - 0.2 * shares[:, 2]
    tree = np.clip(med_tree * sp_tree * np.exp(rng.normal(0, 0.35, n)), 0.05, 3.0)

    # terrain
    elev = np.clip(d["elev"].to_numpy() + rng.normal(0, 80, n), 150, 2000)
    slope = np.clip(d["slope"].to_numpy() + rng.normal(0, 3, n), 1, 40)
    p90 = np.maximum(slope * 1.6 + rng.normal(0, 2, n), slope + 0.5)
    pct30 = 100.0 / (1.0 + np.exp(-(p90 - 38.0) / 4.0))
    tri = np.maximum(1.0, 3.0 + slope * 1.1 + rng.normal(0, 1.5, n))
    north = np.clip(rng.normal(0, 0.35, n), -1, 1)

    cable = (p90 > 35) & (rng.random(n) < 0.5) | (rng.random(n) < 0.02)
    method = np.where(cable, "cable", "tractor")

    dist_m = np.clip((150 + slope * 15) * np.exp(rng.normal(0, 0.5, n)), 100, 2000)
    skid = SKID_CLASSES[np.abs(dist_m[:, None] - SKID_CLASSES[None, :]).argmin(axis=1)]

    year = rng.choice(YEARS, n, p=YEAR_WEIGHTS / YEAR_WEIGHTS.sum())

    df = pd.DataFrame(
        {
            "os_key": d["os_key"],
            "ds_key": d["ds_key"],
            "harvest_year": year,
            "apv_area_ha": area,
            "volume_gross_m3": vol_gross,
            "volume_net_m3": vol_net,
            "volume_per_ha_m3": vol_ha,
            "mean_tree_volume_m3": tree,
            **{c: shares[:, k] for k, c in enumerate(SHARE_COLS)},
            "dominant_species": np.array(SPECIES)[dom_idx],
            "harvest_type": htype,
            "extraction_distance_m": dist_m,
            "skidding_distance_class_m": skid,
            "extraction_method_planned": method,
            "min_wage_ron": [MIN_WAGE[int(y)] for y in year],
            "agg_elev_mean": elev,
            "agg_slope_mean": slope,
            "agg_slope_p90": p90,
            "agg_slope_pct_gt_30": pct30,
            "agg_tri_mean": tri,
            "agg_northness_mean": north,
        }
    )

    # ---- cost (uses TRUE latent values, before missingness is applied)
    shares_arr = df[SHARE_COLS].to_numpy()
    f_species = shares_arr @ np.array([SPECIES_FACTOR[s] for s in SPECIES])
    f_dist = 1.0 + COEF["distance_per_500m"] * dist_m / 500.0
    f_slope = 1.0 + COEF["slope_per_deg_above_10"] * np.maximum(0.0, slope - 10.0)
    f_tree = (tree / COEF["tree_size_ref_m3"]) ** COEF["tree_size_exponent"]
    f_vol = (np.clip(vol_net, 5, 2000) / COEF["volume_ref_m3"]) ** COEF["volume_exponent"]
    f_method = np.where(cable, COEF["cable_factor"], 1.0)
    f_ds = df["ds_key"].map(DS_EFFECT).to_numpy()
    base = np.array([HARVEST_TYPES[t][1] for t in htype])
    real_noiseless_unscaled = base * f_dist * f_slope * f_tree * f_vol * f_species * f_method * f_ds

    noise = np.exp(rng.normal(0, COEF["noise_sigma"], n))
    outl = rng.random(n) < COEF["outlier_rate"]
    outl_f = np.where(rng.random(n) < 0.5, COEF["outlier_factors"][0], COEF["outlier_factors"][1])
    noise = np.where(outl, noise * outl_f, noise)

    infl = np.array([cpi[int(y)] / 100.0 for y in year])  # nominal/real(2025) ratio
    df["_real_noiseless_unscaled"] = real_noiseless_unscaled
    df["_noise"] = noise
    df["_infl"] = infl
    df["_margin"] = rng.uniform(*COEF["margin_range"], n)
    km = np.clip(np.exp(rng.normal(np.log(35.0), 0.6, n)), 5, 200)
    df["_transport_real"] = (
        (COEF["transport_base_ron_m3"] + km * COEF["transport_rate_ron_m3_km"])
        * np.exp(rng.normal(0, COEF["transport_noise_sigma"], n))
    )
    df["_haul_km"] = km
    # missingness masks drawn here to keep the RNG stream fixed
    df["_m_tree"] = rng.random(n) < MISSING["mean_tree_volume_m3"]
    df["_m_dist"] = rng.random(n) < MISSING["extraction_distance_m"]
    df["_m_species"] = rng.random(n) < MISSING["species_block"]
    df["_m_terrain"] = rng.random(n) < MISSING["terrain_block"]
    df["_m_skid"] = rng.random(n) < MISSING["skidding_distance_class_m"]
    df["_m_method"] = rng.random(n) < MISSING["extraction_method_planned"]
    return df


def finish(df: pd.DataFrame, scale: float) -> pd.DataFrame:
    """Apply calibration scale, derive targets and leakage columns, apply missingness."""
    n = len(df)
    real_noiseless = df["_real_noiseless_unscaled"].to_numpy() * scale
    real = real_noiseless * df["_noise"].to_numpy()
    nominal = real * df["_infl"].to_numpy()
    margin = df["_margin"].to_numpy()
    vmt = nominal / (1.0 - margin)
    t_real = df["_transport_real"].to_numpy()

    out = df.drop(columns=[c for c in df.columns if c.startswith("_")]).copy()
    out.insert(0, "obs_id", [f"syn_{i + 1:05d}" for i in range(n)])
    out.insert(3, "apv_key", [f"syn_apv_{i + 1:05d}" for i in range(n)])
    out["exploit_cost_ron_m3_nominal"] = nominal
    out["deflator_base_year"] = BASE_YEAR
    out["deflator_factor"] = 1.0 / df["_infl"].to_numpy()
    out["exploit_cost_ron_m3_real"] = real
    out["target_exploitation"] = real
    out["target_exploitation_noiseless"] = real_noiseless
    out["haul_km"] = df["_haul_km"].to_numpy()  # transport distance driving the transport cost
    out["transport_cost_ron_m3_nominal"] = t_real * df["_infl"].to_numpy()
    out["transport_cost_ron_m3_real"] = t_real
    out["target_transport"] = t_real
    out["vmt_lei_m3"] = vmt
    out["apv_price_lei_m3"] = vmt - nominal
    out["contract_value_total_ron"] = nominal * out["volume_net_m3"].to_numpy()

    # missingness (NaN / None, never 0)
    out.loc[df["_m_tree"].to_numpy(), "mean_tree_volume_m3"] = np.nan
    out.loc[df["_m_dist"].to_numpy(), "extraction_distance_m"] = np.nan
    ms = df["_m_species"].to_numpy()
    out.loc[ms, SHARE_COLS] = np.nan
    out["dominant_species"] = out["dominant_species"].astype(object)
    out.loc[ms, "dominant_species"] = None
    out.loc[df["_m_terrain"].to_numpy(), TERRAIN_COLS] = np.nan
    out.loc[df["_m_skid"].to_numpy(), "skidding_distance_class_m"] = np.nan
    out["extraction_method_planned"] = out["extraction_method_planned"].astype(object)
    out.loc[df["_m_method"].to_numpy(), "extraction_method_planned"] = None

    out["harvest_year"] = out["harvest_year"].astype("int64")
    out["group_os"] = out["os_key"]
    out["is_synthetic"] = True
    out["generator_version"] = GENERATOR_VERSION
    return out


# --------------------------------------------------------------------------- split


def assign_split(df: pd.DataFrame, salt: str) -> pd.DataFrame:
    df = df.copy()
    keys = sorted(df["os_key"].unique())
    is_test = {k: stable_hash(f"{salt}|{k}") % 100 < 20 for k in keys}
    df["split"] = np.where(df["os_key"].map(is_test), "test", "train")
    train_keys = [k for k in keys if not is_test[k]]
    order = sorted(train_keys, key=lambda k: (stable_hash(f"cv|{salt}|{k}"), k))
    fold = {k: i % 5 for i, k in enumerate(order)}
    df["cv_fold"] = df["os_key"].map(fold).astype("float64")  # NaN for test rows
    return df


def split_score(df: pd.DataFrame) -> tuple[float, bool]:
    tr = df.loc[df["split"] == "train", "target_exploitation"]
    te = df.loc[df["split"] == "test", "target_exploitation"]
    if len(te) == 0 or len(tr) == 0:
        return 9.9, False
    dev = max(abs(te.quantile(q) / tr.quantile(q) - 1.0) for q in (0.25, 0.5, 0.75))
    frac = len(te) / len(df)
    ok = dev <= 0.10 and 0.14 <= frac <= 0.26
    return dev + max(0.0, abs(frac - 0.2) - 0.06) * 5, ok


def choose_split(df: pd.DataFrame) -> tuple[pd.DataFrame, str, float]:
    best = None
    for i in range(200):
        salt = f"s{i}"
        cand = assign_split(df, salt)
        score, ok = split_score(cand)
        if best is None or score < best[0]:
            best = (score, salt, cand)
        if ok:
            return cand, salt, score
    return best[2], best[1], best[0]


# --------------------------------------------------------------------------- calibration

QS = [0.05, 0.10, 0.25, 0.50, 0.75, 0.90, 0.95]


def load_real(path: str | None) -> pd.DataFrame | None:
    if not path or not Path(path).exists():
        return None
    r = pd.read_parquet(path, columns=["exploit_cost_ron_m3_fisa", "harvest_year"])
    r = r[r["exploit_cost_ron_m3_fisa"].between(20, 400)]
    return r if len(r) else None


def calibration_table(syn: pd.DataFrame, real: pd.DataFrame | None) -> tuple[pd.DataFrame, float]:
    recent = syn[syn["harvest_year"].isin([2024, 2025])]
    cols = {
        "synthetic 2024-25 (nominal)": recent["exploit_cost_ron_m3_nominal"],
        "synthetic all (nominal)": syn["exploit_cost_ron_m3_nominal"],
        "synthetic all (real 2025)": syn["exploit_cost_ron_m3_real"],
    }
    if real is not None:
        rr = real[real["harvest_year"].isin([2024, 2025])]
        cols["real fisa 2024-25"] = rr["exploit_cost_ron_m3_fisa"]
        cols["real fisa all"] = real["exploit_cost_ron_m3_fisa"]
    tbl = pd.DataFrame({k: v.quantile(QS).to_numpy() for k, v in cols.items()}, index=[f"q{int(q * 100):02d}" for q in QS])
    tbl.loc["n"] = [len(v) for v in cols.values()]
    return tbl, float(recent["exploit_cost_ron_m3_nominal"].median()) if len(recent) else float("nan")


def to_md(tbl: pd.DataFrame) -> str:
    cols = list(tbl.columns)
    lines = ["| quantile | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    for idx, row in tbl.iterrows():
        fmt = (lambda v: f"{int(v)}") if idx == "n" else (lambda v: f"{v:.1f}")
        lines.append(f"| {idx} | " + " | ".join(fmt(v) for v in row) + " |")
    return "\n".join(lines)


# --------------------------------------------------------------------------- main


def generate(n: int, seed: int, real: pd.DataFrame | None) -> tuple[pd.DataFrame, float, float]:
    rng = np.random.default_rng(seed)
    dist = make_districts(rng)
    lots = make_lots(rng, n, dist)

    target_median = DEFAULT_TARGET_MEDIAN
    if real is not None:
        rr = real[real["harvest_year"].isin([2024, 2025])]
        if len(rr):
            target_median = float(rr["exploit_cost_ron_m3_fisa"].median())
    mask = lots["harvest_year"].isin([2024, 2025]).to_numpy()
    if not mask.any():
        mask = np.ones(len(lots), bool)
    nominal_unscaled = (
        lots["_real_noiseless_unscaled"] * lots["_noise"] * lots["_infl"]
    ).to_numpy()
    scale = target_median / float(np.median(nominal_unscaled[mask]))
    return finish(lots, scale), scale, target_median


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--n", type=int, default=1500)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--out", required=True)
    ap.add_argument("--real", default=None, help="observations_all.parquet (optional)")
    args = ap.parse_args(argv)

    real = load_real(args.real)
    df, scale, target_median = generate(args.n, args.seed, real)
    df, salt, split_dev = choose_split(df)

    tbl, med = calibration_table(df, real)
    md = [
        "# Calibration: synthetic vs real exploitation cost (RON/m3)",
        "",
        f"generator `{GENERATOR_VERSION}`, seed {args.seed}, n={len(df)}, "
        f"calibration scale {scale:.4f}, target median {target_median:.1f}",
        "",
        to_md(tbl),
        "",
        "Real rows: `exploit_cost_ron_m3_fisa` between 20 and 400"
        + ("" if real is not None else " (NOT AVAILABLE; default target median used)"),
        "",
    ]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "calibration.md").write_text("\n".join(md), encoding="utf-8")
    print("\n".join(md))

    train = df[df["split"] == "train"].reset_index(drop=True)
    test = df[df["split"] == "test"].reset_index(drop=True)
    assert not set(train["os_key"]) & set(test["os_key"])
    df.to_parquet(out / "synthetic_all.parquet", index=False)
    train.to_parquet(out / "train.parquet", index=False)
    test.to_parquet(out / "eval.parquet", index=False)

    cfg = {
        "generator_version": GENERATOR_VERSION,
        "seed": args.seed,
        "n": int(len(df)),
        "split_salt": salt,
        "split_rule": "stable_hash(salt|os_key) % 100 < 20 -> test",
        "split_quartile_deviation": round(split_dev, 4),
        "n_train": int(len(train)),
        "n_eval": int(len(test)),
        "n_train_districts": int(train["os_key"].nunique()),
        "n_eval_districts": int(test["os_key"].nunique()),
        "calibration_scale": scale,
        "calibration_target_median_2024_25": target_median,
        "calibration_used_real": real is not None,
        "synthetic_median_2024_25_nominal": med,
        "coefficients": COEF,
        "base_cost_by_harvest_type_before_scale": {k: v[1] for k, v in HARVEST_TYPES.items()},
        "harvest_type_frequency": {k: v[0] for k, v in HARVEST_TYPES.items()},
        "species_factor": SPECIES_FACTOR,
        "directorate_effect": DS_EFFECT,
        "cpi_rates": {str(k): v for k, v in CPI_RATES.items()},
        "cpi_base_year": BASE_YEAR,
        "missingness": MISSING,
        "formula": "cost_real = scale*base(type)*f_dist*f_slope*f_tree*f_vol*f_species*f_method*f_ds"
        " (noiseless); target = noiseless*lognormal(0,sigma)*outlier; nominal = real*cpi(year)/cpi(2025)",
    }
    (out / "generator_config.json").write_text(json.dumps(cfg, indent=2, sort_keys=True), encoding="utf-8")
    print(
        f"train {len(train)} rows / {cfg['n_train_districts']} districts; "
        f"eval {len(test)} rows / {cfg['n_eval_districts']} districts; salt {salt}"
    )

    if not (MEDIAN_LOW <= med <= MEDIAN_HIGH):
        print(f"FAIL: synthetic median 2024-25 {med:.1f} outside {MEDIAN_LOW}-{MEDIAN_HIGH}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

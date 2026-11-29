# Plan: synthetic exploitation-cost training data, model and evaluation

**Date:** 2026-11-28 · **Status:** proposed

## Why

The OCR output (`data/CSV/seap_*.csv` → `forestguard costdata run`) gives too little to train on.
In dataset `cd-c125283c5f34` there are 643 observations, but only **1** row passes the training
checks for exploitation and **0** for transport. About **89** rows have a plausible fișa
exploitation cost (20–400 RON/m³). These 89 rows are the calibration examples for the
synthetic generator and the only real-world check for the model.

Real calibration values (89 plausible fișa rows):

| Field | median | IQR | range |
|---|---|---|---|
| `exploit_cost_ron_m3_fisa` | 145 | 123–158 | 50–263 |
| `vmt_lei_m3` | 239 | 225–267 | 140–355 |
| `apv_price_lei_m3` | 95 | 79–128 | 0.2–251 |
| `volume_net_m3` | 163 | 21–372 | 0.3–43 000 |
| skidding class (m) | 1 125 | 225–1 375 | 150–1 875 |
| `harvest_year` | 2025 | 2016–2025 | 2011–2026 |

## Goal

1. A Python script that writes **1 500** synthetic rows in the `observations_all` column layout.
2. A split into **train (~80 %, ~1 200 rows)** and **eval (~20 %, ~300 rows)**, grouped by
   district (`os_key`) as in spec §11.4.
3. A trained exploitation-cost model saved to disk.
4. An evaluation report: test-set metrics, baselines, cross-validation, and a check on the real
   rows.

## Who does what

The work goes to **Sonnet 5.5 at medium effort** subagents wherever possible
(`Agent` with `model: "sonnet"`, `effort: "medium"`). Opus writes this plan, sets the shared
column contract below, and reviews the results.

| Step | Agent | Runs with |
|---|---|---|
| S1 Generator script + data | Sonnet 5.5 / medium | in parallel with S2 |
| S2 Train/eval script | Sonnet 5.5 / medium | in parallel with S1 |
| S3 Run training and evaluation | Sonnet 5.5 / medium | after S1 + S2 |
| S4 Review: leakage, metrics, report | Opus | after S3 |

S1 and S2 can run in parallel because both follow the column contract in this plan.

## Column contract (shared by S1 and S2)

Names match `observations_all.parquet`, so the same training code can later run on real data.

- **IDs / grouping:** `obs_id`, `ds_key`, `os_key`, `group_os`, `apv_key`, `split`, `cv_fold`,
  `is_synthetic` (always `true`), `generator_version`.
- **Features (F):** `harvest_year`, `ds_key` (categorical), `apv_area_ha`, `volume_gross_m3`,
  `volume_net_m3`, `volume_per_ha_m3`, `mean_tree_volume_m3`, `share_resinous`, `share_beech`,
  `share_oak`, `share_other_hardwood`, `share_softwood_broadleaf`, `dominant_species`,
  `harvest_type`, `extraction_distance_m`, `skidding_distance_class_m`,
  `extraction_method_planned`, `min_wage_ron`, `agg_elev_mean`, `agg_slope_mean`,
  `agg_slope_p90`, `agg_slope_pct_gt_30`, `agg_tri_mean`, `agg_northness_mean`.
- **Targets (T):** `exploit_cost_ron_m3_nominal`, `exploit_cost_ron_m3_real` (=
  `target_exploitation`), and `transport_cost_ron_m3_real` (= `target_transport`; generated,
  not trained in this round).
- **Leakage columns (X), kept in the file but never used as features:**
  `contract_value_total_ron`, `vmt_lei_m3`, `apv_price_lei_m3`.
- **Ground truth (for evaluation only):** `target_exploitation_noiseless`.

## S1 – Generator `backend/scripts/gen_synthetic_costdata.py`

CLI: `--n 1500 --seed 42 --out data/costdata/70_synthetic/syn-v1 --real <observations_all.parquet>`.
Uses only numpy and pandas. The same seed gives byte-identical output.

1. **Districts.** 60 synthetic districts (`os_key` `syn_os_01`…`syn_os_60`) in 6 directorates
   (`ds_key`, Maramureș is one). Each district gets a terrain profile (mean elevation 300–1 600 m,
   mean slope 5–35°) and a typical species mix (resinous mountain, beech, oak hills). This makes
   the grouped split meaningful.
2. **Lots per district.** Lot counts are Poisson-varied around 25 per district, adding up to
   exactly 1 500. Per lot, draw values that depend on each other:
   - `harvest_type` from frequencies like real Romsilva lots (progressive/successive,
     hygiene, accidental, clearcut on resinous, thinning…).
   - `apv_area_ha` lognormal (0.2–40 ha); `volume_per_ha_m3` depends on type (thinning low,
     clearcut high); gross volume = area × per-ha; net ≈ 0.85–0.92 × gross.
   - `mean_tree_volume_m3` depends on type and species (0.05–3).
   - Slope/TRI/elevation = district profile + lot noise; `extraction_method_planned` = cable
     when slope p90 > 35° with some probability, otherwise tractor.
   - `extraction_distance_m` 100–2 000 m, correlated with slope;
     `skidding_distance_class_m` = the class midpoint (150.5, 250.5, … 1 875.5, as in the real
     data).
   - `harvest_year` 2011–2026, weighted toward 2023–2026 as in the real data; `min_wage_ron`
     from a yearly table.
3. **Cost (known formula, multiplicative):**
   `cost = base(harvest_type) × f_distance × f_slope × f_tree_size × f_volume × f_species × f_method × f_ds × inflation(year)`
   - distance: + ~0.10 per 500 m of skidding; slope: + ~1.2 % per degree above 10°;
   - small trees cost more per m³ (log effect); small lots cost more (scale effect, log volume);
   - cable +25 %; small multiplicative effect per directorate.
   - Real cost = nominal deflated to 2025 with the same factor the pipeline uses.
   - Noise: lognormal σ ≈ 0.10, plus ~2 % outliers (×0.6 or ×1.6) to imitate OCR mistakes.
   - **Calibrate** `base` so the 2024–2025 distribution matches the real fișa rows (median
     ≈ 145, IQR ≈ 123–158). The script prints a comparison table (synthetic vs real quantiles)
     and fails if the synthetic median is outside 130–160.
4. **Derived economics (X):** `vmt_lei_m3` ≈ cost / (1 − margin) with margin 0.35–0.45;
   `apv_price_lei_m3` = VMT − cost; `contract_value_total_ron` = cost × net volume. Transport
   cost: base + km × rate.
5. **Missing values** like the real data: e.g. `mean_tree_volume_m3` 40 % null,
   `extraction_distance_m` 30 % null, species shares 20 % null, terrain 10 % null. Never fill
   with 0.
6. **Split:** `split = "test"` when `stable_hash(os_key) mod 100 < 20`, else `"train"`
   (≈ 12 of 60 districts). `cv_fold` 0–4 by stable hash on the training districts. The script
   checks that no district is in both sets and that the test target quartiles are close to the
   training ones; if not, it changes the salt and writes the salt to the config.
7. **Outputs** in `data/costdata/70_synthetic/syn-v1/`: `synthetic_all.parquet`,
   `train.parquet`, `eval.parquet`, `generator_config.json` (seed, salt, formula coefficients,
   row counts), and `calibration.md` (synthetic vs real quantiles).
8. **Tests** `backend/tests/test_synthetic_costdata.py`: row count = 1 500, determinism, no
   group overlap, value ranges as in the spec, net ≤ gross, species shares sum to 1 when
   present.

## S2 – Train/eval `backend/scripts/train_cost_model.py`

CLI: `--data data/costdata/70_synthetic/syn-v1 --target target_exploitation --out models/ --real <observations_all.parquet>`.
Uses scikit-learn 1.9 (already in `backend/.venv`) and joblib.

1. Load `train.parquet` / `eval.parquet`. Use only the feature list above. The script stops
   with an error if a leakage column or `os_key` ends up in the features.
2. Model: `HistGradientBoostingRegressor` (handles nulls itself), categorical features
   `ds_key`, `harvest_type`, `dominant_species`, `extraction_method_planned`. Target on log
   scale, `loss="absolute_error"` or squared, decided by CV.
3. Small hyperparameter search (≤ 20 settings) with **5-fold GroupKFold on `cv_fold`** within
   train only. Encoders and scaling are fitted inside the folds.
4. Baselines: (a) training median, (b) median per `harvest_type`, (c) Ridge on one-hot +
   standardized features with nulls imputed in a pipeline.
5. Fit the final model on all of train and evaluate **once** on eval.
6. Metrics: MAE, RMSE, MAPE, R², median absolute error, plus the **noise ceiling** (MAE of
   `target_exploitation_noiseless` vs the target on eval). This shows how close the model gets
   to the best possible result.
7. **Real-data check:** predict the ~89 plausible real fișa rows (features they have; rest
   null) and report MAE and bias. This is a rough check, not a reliable score, because most of
   their features are missing.
8. Outputs: `models/cost_exploit_syn-v1.joblib` (model + feature list + data version),
   `reports/eval_syn-v1.json`, `reports/eval_syn-v1.md` (metrics table, baselines, CV mean ± sd,
   top permutation importances, residuals by harvest type and slope class, real-data check),
   and `reports/eval_syn-v1_pred_vs_true.png`.

## S3 – Run

```powershell
backend\.venv\Scripts\python backend\scripts\gen_synthetic_costdata.py --n 1500 --seed 42 --out data\costdata\70_synthetic\syn-v1 --real data\costdata\60_datasets\cd-c125283c5f34\observations_all.parquet
```

```powershell
backend\.venv\Scripts\python -m pytest backend\tests\test_synthetic_costdata.py -q
```

```powershell
backend\.venv\Scripts\python backend\scripts\train_cost_model.py --data data\costdata\70_synthetic\syn-v1 --target target_exploitation --out models --real data\costdata\60_datasets\cd-c125283c5f34\observations_all.parquet
```

## S4 – Review (Opus)

- The importances should match the formula (distance, slope, tree size, harvest type at the
  top). If a column that should not matter is at the top, there is leakage.
- Model MAE should be clearly below the Ridge and median baselines and close to the noise
  ceiling. If it is *below* the ceiling, something is leaking.
- Calibration table: synthetic vs real quantiles agree.
- Write a short summary of the results and limits into `reports/eval_syn-v1.md`.

## Done when

- [ ] `synthetic_all.parquet` has 1 500 rows; train ≈ 1 200 / eval ≈ 300 with no district in
      both
- [ ] Generator tests pass
- [ ] `models/cost_exploit_syn-v1.joblib` exists
- [ ] `reports/eval_syn-v1.md` has the metrics, baselines, noise ceiling and real-data check

## Limits (to state in the report)

- The model learns the formula we wrote, not real market prices. Good synthetic scores
  measure whether the pipeline and model work, not how accurate the model is in practice.
- The calibration rests on 89 OCR rows, all from Maramureș.
- Real use needs retraining on real observations once OCR yield improves. The column contract
  is kept identical so the scripts can be reused.

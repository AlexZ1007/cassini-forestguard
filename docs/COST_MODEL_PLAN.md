# ForestGuard – Harvesting Cost Model: Implementation Plan

**Status:** plan v0.1 · **Date:** 2026-11-28
**Scope:** the supervised model behind the Predictor (Module B): training code, an evaluation
pipeline that shows how good the model is, a model registry, and API endpoints that score new
areas. **No model is trained as part of this work**: the training dataset
(`docs/COST_DATASET_SPEC.md`) is still being filled (the latest export, `cd-c125283c5f34`, has one
eligible exploitation row and no transport rows). Everything is exercised by tests on synthetic data.

---

## 1. What the model predicts

Two regression tasks, one model each, trained from the costdata exports
`data/costdata/60_datasets/<version>/train_{exploitation,transport}.parquet` (spec §11.1):

| Task | Target column | Unit |
|---|---|---|
| `exploitation` | `target` (= `exploit_cost_ron_m3_real`) | RON/m³, base-year RON (`deflator_base_year`) |
| `transport` | `target` (= `transport_cost_ron_m3_real`) | RON/m³, base-year RON |

Each prediction returns **P10 / P50 / P90**, the top drivers, and quality flags (`extrapolated`,
`dem_partial`, …).

## 2. Features

Only columns with role `F` in the export's `schema.json`, and only those available at inference
(spec §11.2). The feature list is **derived from `schema.json` at train time and saved with the
model**; the code never hard-codes it beyond the exclusions below.

| Group | Columns | At inference |
|---|---|---|
| Terrain | all `agg_*` from `ua_terrain` (elev_*, slope_*, tri_*, tpi_*, northness/eastness, flat_fraction, relief, hypsometric, area) | Computed server-side from the polygon (§5) |
| Stand / APV | `volume_net_m3`, `volume_gross_m3`, `apv_area_ha`, `volume_per_ha_m3`, `share_*`, `dominant_species`, `extraction_distance_m`, `skidding_distance_class_m` | Optional request fields; NaN when absent |
| Time | `harvest_year` | Request field, default current year |
| Region | `ds_code` (categorical) | Request field or derived later; NaN allowed |

Always excluded (blocked, test enforces): role `X`/`M`/`Q`/`ID` columns, `os_key`/`group_os`
(split group, does not generalize), `vmt_lei_m3` (price, not cost driver — exclude unless a named
experiment), the other task's target, `agg_valid_cell_coverage`, `agg_nodata_fraction`,
`agg_edge_cell_fraction` (quality columns used for flags, not as features).

Categoricals (`ds_code`, `dominant_species`) are encoded **inside** the model pipeline (fitted per
fold, spec §11.3 rule 6), unknown categories map to "missing".

## 3. Model

Small-data regime (hundreds of rows expected), so the trainer fits several candidates and picks by
grouped-CV MAE:

| Candidate | Definition |
|---|---|
| `baseline_median` | Weighted median of the training target (sanity floor) |
| `ridge` | Median-impute + standardize + one-hot + `RidgeCV` on `log(target)` |
| `hgb` (expected winner) | `HistGradientBoostingRegressor` on `log(target)`, native NaN + categorical support, regularized (`max_depth=3`, `min_samples_leaf≈max(5, n/20)`, `l2_regularization`, early stopping off for tiny n) |

Uncertainty: for the chosen family, fit `loss="quantile"` models at α = 0.1 and 0.9 (HGB) — for
`ridge`, use the empirical residual quantiles from CV (conformal-style). Enforce
`p10 ≤ p50 ≤ p90` by sorting. Sample weights = `sample_weight_dedup`.

Drivers: per-prediction contribution for each feature = P50(row) − P50(row with feature set to its
training median), top 5 by |value|, signed, in RON/m³. (No `shap` dependency.)

Out-of-distribution: store per-feature 1st–99th percentile of the training data; a request whose
feature falls outside is flagged `extrapolated` with the offending feature names (SPECS E3.4).

## 4. Training & evaluation pipeline

New package `backend/src/forestguard/costmodel/`:

| Module | Responsibility |
|---|---|
| `config.py` | Paths (`data/costmodel/models`), min rows, seeds; reads `[costmodel]` section of `backend/costdata.toml` |
| `features.py` | Feature selection from `schema.json`, exclusion rules, frame building for train and inference (shared code path) |
| `model.py` | Candidate definitions, `CostModel` wrapper (fit, predict quantiles, drivers, OOD check), save/load via `joblib` |
| `train.py` | Load dataset version (or `LATEST`), filter `train_eligible`, CV + test evaluation, candidate selection, final refit on train split, write model dir |
| `evaluate.py` | Metrics + plots + report for a trained model (also re-runnable on a newer dataset) |
| `registry.py` | List models, `ACTIVE` pointer per task, load active model (cached by mtime) |
| `inference.py` | Polygon → terrain features (§5) → feature row → prediction |
| `cli.py` | Typer sub-app mounted as `forestguard costmodel` |

Splits follow the dataset exactly (spec §11.4): `split == "test"` is the held-out set (never used
for selection), `cv_fold` gives 5-fold GroupKFold on the rest. No re-splitting in the model code.

**Metrics** (per candidate, CV mean ± std, and on test for the selected model): MAE, RMSE, MAPE,
median APE, R², and for quantiles: P10–P90 interval coverage (target ≈ 80 %) and mean interval
width; plus the improvement over `baseline_median` in %. Breakdown of MAE by `ds_code` and by
`harvest_year`.

**Report artifacts** in `data/costmodel/models/<model_id>/`:

- `model.joblib` — fitted pipeline(s) for P10/P50/P90
- `model_card.json` — model_id, task, dataset_version, feature list + roles, candidate chosen,
  hyperparameters, n_train/n_test, training ranges (p1/p99), library versions, created_at
- `metrics.json` — all metrics above, per candidate and for the final model
- `predictions_cv.parquet`, `predictions_test.parquet` — obs_id, target, p10/p50/p90, fold
- `plots/` (matplotlib, PNG): predicted vs actual (CV and test), residuals vs predicted,
  permutation feature importance, interval coverage calibration, error by `ds_code`
- `REPORT.md` — human-readable summary linking the plots

`model_id = cm-<task>-<hash of dataset_version + config + code version>` (deterministic, like
`cd-<hash>`).

**Guards:** training refuses when eligible rows < `min_rows` (default 30) or fewer than 3 distinct
`group_os` values, unless `--force`; with `--force` it still writes the report with a prominent
"insufficient data" warning. Training never auto-activates a model.

**CLI:**

```
uv run forestguard costmodel train [--dataset cd-…|LATEST] [--task exploitation|transport|all] [--force]
uv run forestguard costmodel evaluate <model_id> [--dataset cd-…]   # re-score on another export
uv run forestguard costmodel list
uv run forestguard costmodel activate <model_id>
uv run forestguard costmodel predict --geojson area.geojson [--task …] [--volume-net-m3 …]
```

## 5. Inference on a new area

`inference.py`:

1. Input polygon in WGS84 GeoJSON (Polygon / MultiPolygon). Validate (non-empty, inside Romania
   bbox, area ≤ configurable max, default 2 000 ha).
2. Reproject to the work CRS (`cfg.dem["work_crs"]`, EPSG:3844) with the same GDAL path the
   costdata stages use.
3. Reuse **exactly** the training code path: `DemSource(cfg.dem, cfg.paths.raw).window(bounds +
   halo)` then `costdata.stages.terrain.terrain_features(...)`, prefix keys with `agg_`, add
   `agg_area_ha`. No reimplementation of terrain math.
4. Merge optional APV/stand fields from the request; missing → NaN (the model handles NaN; never
   zero-fill, spec R-QA-2).
5. Predict with the active model for each requested task; attach drivers, OOD flags, terrain QA
   flags (`dem_partial` if nodata_fraction > 0.2, refuse if > 0.5).
6. Cache terrain features per geometry hash (in-memory LRU) so repeated evaluation is cheap.

## 6. API

New router `backend/src/forestguard/api/routes/costmodel.py`, prefix `/api/costmodel`, schemas in
`api/schemas.py`:

| Method & path | Purpose |
|---|---|
| `GET /models` | All registered models: id, task, dataset_version, created_at, active flag, headline metrics (test MAE, R², coverage), `insufficient_data` flag |
| `GET /models/{model_id}` | Model card + full metrics |
| `GET /models/{model_id}/plots/{name}` | Serve a report PNG |
| `POST /predict` | Body: `{ geometry: GeoJSON, tasks?: ["exploitation","transport"], stand?: {volume_net_m3, apv_area_ha, share_resinous, …, harvest_year, extraction_distance_m, ds_code} }` → per task `{model_id, p10, p50, p90, unit: "RON/m3", drivers: [{feature, label, impact}], flags: [...]}` plus the computed terrain features |
| `POST /predict/batch` | GeoJSON FeatureCollection (≤ 200 features) → the same per feature, for scoring the Predictor's cells |

Errors: `503` with a clear message when no active model exists for a task (the normal state until
data is ready); `422` for invalid geometry; `502` when DEM tiles cannot be fetched.

Frontend wiring (replacing the heuristic in `frontend/src/predictor/engine.ts`) is **out of scope**
for this step; the API contract above is what it will call.

## 7. Dependencies

Add with `uv add`: `scikit-learn`, `joblib`, `matplotlib`, `pandas` (if not transitively present).
No `shap`, no `lightgbm`.

## 8. Tests (`backend/tests/test_costmodel.py`, offline)

- Synthetic dataset fixture: writes a fake export dir (`schema.json`, `train_*.parquet`) with ~200
  rows, 10 districts, known relation (cost rises with slope and extraction distance, noise).
- Feature selection excludes every X/M/Q/ID column, `group_os`, the other target (VR-31 style).
- Training runs end-to-end, picks a non-baseline model, beats baseline MAE, writes all artifacts;
  deterministic `model_id`; test split never seen during CV selection.
- Min-row guard raises without `--force`.
- Quantiles ordered; coverage computed; OOD flag triggers for an out-of-range feature.
- Inference with a synthetic DEM GeoTIFF (`dem.source = "file"`, as in `test_costdata.py`)
  produces the same `agg_*` keys as the training table.
- API: `/models` empty list and `/predict` 503 with no active model; after activating a fixture
  model, `/predict` returns ordered p10/p50/p90, drivers and flags; invalid geometry → 422.
- All artifacts written under `tmp_path`; nothing touches `data/costmodel`.

## 9. Definition of done

- `uv run pytest` and `uv run ruff check` pass.
- `forestguard costmodel train` on the real `LATEST` export exits with the insufficient-data
  message (do **not** run with `--force` on real data; no model directory in `data/`).
- `docs/COST_MODEL_PLAN.md` gets a short "Implementation notes" section listing what was built and
  any deviation from this plan; `backend/README.md` documents the CLI and endpoints.

---

## 10. Implementation notes (2026-11-28)

**Built:** `backend/src/forestguard/costmodel/` (`config`, `features`, `model`, `train`, `evaluate`,
`registry`, `inference`, `cli`), CLI mounted as `forestguard costmodel` in `forestguard/cli.py`,
router `api/routes/costmodel.py` + schemas in `api/schemas.py` (mounted under `/api`), `[costmodel]`
section in `backend/costdata.toml`, deps `scikit-learn joblib matplotlib pandas` in
`pyproject.toml`/`uv.lock`, tests in `backend/tests/test_costmodel.py` (synthetic data under
`tmp_path`; nothing is written to `data/costmodel`). No model was trained on real data: on
`cd-c125283c5f34` `costmodel train` refuses (1 eligible exploitation row, 0 transport).

**Deviations and decisions:**
- `volume_basis` (role F, string) is excluded: it describes how the volume was derived and is
  unknown for a new area. Categorical features are the role-F columns typed `string` in
  `schema.json` (`ds_code`, `dominant_species`).
- P50 comes from a squared-error HGB on log(target) (not a quantile-0.5 model); P10/P90 are HGB
  quantile models. Ridge/baseline intervals use residual quantiles of the out-of-fold predictions
  (baseline: weighted target quantiles); CV coverage for ridge is therefore slightly optimistic,
  test coverage is honest.
- Candidate selection uses unweighted mean fold MAE (RON/m3); sample weights are used in fitting.
  With fewer than 2 CV folds (only possible with `--force`) candidates are not compared and the
  baseline is stored.
- Permutation importance is computed on the test split if it has >= 10 rows, else on the train
  split (`feature_importance_source` in `metrics.json`).
- Extra guard: a model trained with `--force` is flagged `insufficient_data`; `activate` refuses it
  without `--force`. Extra response flags: `dem_version_mismatch` (inference DEM differs from the
  training dataset's) and `insufficient_training_data`. `extrapolated_features` lists the names.
- `/predict/batch` returns one item per feature (`prediction` or `error`), so one bad polygon does
  not fail the request; a missing DEM or no active model still fails the whole request.
- `evaluate` writes into `<model>/evaluations/<dataset>/` and defaults to the `test` split (`--split
  all` to score a whole newer export).
- Model ids hash task, dataset version, fit-relevant config (`min_rows`, `seed`, ...), code version
  and the feature list.
- Environment note: `uv add` could not finish because a running `forestguard serve` locked
  `.venv/Scripts/forestguard.exe`; dependencies were added to `pyproject.toml` by hand, `uv lock`
  run and the packages installed with `uv pip install`. A plain `uv run` re-syncs fine once the
  server is stopped.

# Exploitation-cost model evaluation (syn-v1)

Target `target_exploitation` (log-transformed for fitting). Data: `data\costdata\70_synthetic\syn-v1`. scikit-learn 1.9.1. Train 1197 rows, eval 303 rows (district-grouped split).

Scores on synthetic data measure whether the pipeline works, not real-world accuracy.

## Eval-set metrics (evaluated once)

| model | MAE | RMSE | MAPE_pct | R2 | median_AE |
|---|---|---|---|---|---|
| HGB (final) | 16.670 | 23.765 | 10.788 | 0.657 | 11.447 |
| global_median | 31.291 | 41.302 | 19.850 | -0.036 | 26.497 |
| median_per_harvest_type | 21.438 | 30.663 | 13.662 | 0.429 | 16.988 |
| ridge | 16.780 | 23.844 | 11.093 | 0.655 | 12.058 |
| noise ceiling (noiseless vs target) | 14.104 | 21.059 | 9.266 | 0.731 | 9.951 |

## 5-fold grouped CV on train (predefined `cv_fold`)

| model | MAE_cv | RMSE_cv |
|---|---|---|
| HGB (best params) | 16.049 +/- 1.365 | 21.781 +/- 2.085 |
| global_median | 31.547 +/- 2.049 | 41.472 +/- 3.190 |
| median_per_harvest_type | 21.557 +/- 1.978 | 29.765 +/- 3.233 |
| ridge | 16.261 +/- 1.228 | 22.038 +/- 1.985 |

Best params: `{"loss": "squared_error", "learning_rate": 0.1, "max_leaf_nodes": 4, "min_samples_leaf": 20, "max_iter": 150, "l2_regularization": 1.0}`

### Search (20 settings, sorted by CV MAE)

| loss | learning_rate | max_leaf_nodes | min_samples_leaf | max_iter | l2_regularization | MAE_cv | sd |
|---|---|---|---|---|---|---|---|
| squared_error | 0.100 | 4 | 20 | 150 | 1.000 | 16.049 | 1.365 |
| squared_error | 0.030 | 8 | 20 | 300 | 1.000 | 16.063 | 1.409 |
| squared_error | 0.030 | 8 | 40 | 300 | 1.000 | 16.067 | 1.384 |
| squared_error | 0.030 | 8 | 10 | 300 | 1.000 | 16.197 | 1.383 |
| absolute_error | 0.060 | 4 | 20 | 200 | 1.000 | 16.236 | 1.321 |
| squared_error | 0.060 | 8 | 10 | 200 | 1.000 | 16.263 | 1.370 |
| absolute_error | 0.100 | 4 | 10 | 150 | 1.000 | 16.283 | 1.186 |
| squared_error | 0.060 | 8 | 20 | 200 | 1.000 | 16.314 | 1.459 |
| absolute_error | 0.030 | 8 | 40 | 300 | 1.000 | 16.344 | 1.463 |
| absolute_error | 0.060 | 16 | 40 | 200 | 1.000 | 16.427 | 1.281 |
| absolute_error | 0.030 | 16 | 20 | 300 | 1.000 | 16.430 | 1.277 |
| absolute_error | 0.100 | 8 | 20 | 150 | 1.000 | 16.453 | 1.265 |
| absolute_error | 0.030 | 16 | 10 | 300 | 1.000 | 16.497 | 1.114 |
| squared_error | 0.030 | 16 | 40 | 300 | 1.000 | 16.509 | 1.230 |
| squared_error | 0.030 | 16 | 10 | 300 | 1.000 | 16.513 | 1.318 |
| absolute_error | 0.100 | 8 | 10 | 150 | 1.000 | 16.567 | 1.229 |
| absolute_error | 0.100 | 16 | 20 | 150 | 1.000 | 16.588 | 1.188 |
| squared_error | 0.100 | 16 | 10 | 150 | 1.000 | 16.599 | 1.307 |
| squared_error | 0.060 | 16 | 40 | 200 | 1.000 | 16.688 | 1.298 |
| squared_error | 0.100 | 16 | 40 | 150 | 1.000 | 16.785 | 1.458 |

## Top-15 permutation importances (eval, MAE increase)

| feature | MAE_increase | sd |
|---|---|---|
| harvest_type | 11.8001 | 0.6368 |
| extraction_method_planned | 2.0679 | 0.3321 |
| agg_slope_mean | 0.8721 | 0.3152 |
| ds_key | 0.7291 | 0.1887 |
| volume_gross_m3 | 0.7228 | 0.2342 |
| volume_net_m3 | 0.5790 | 0.2301 |
| extraction_distance_m | 0.5385 | 0.1243 |
| mean_tree_volume_m3 | 0.4762 | 0.1835 |
| skidding_distance_class_m | 0.4303 | 0.0708 |
| agg_slope_p90 | 0.2447 | 0.0889 |
| agg_tri_mean | 0.2078 | 0.1445 |
| volume_per_ha_m3 | 0.2043 | 0.1520 |
| apv_area_ha | 0.0801 | 0.0687 |
| share_resinous | 0.0605 | 0.0293 |
| agg_elev_mean | 0.0601 | 0.1308 |

## Residuals by harvest type (eval)

| harvest_type | n | MAE | bias | bias_pct |
|---|---|---|---|---|
| accidental | 26 | 16.065 | -9.581 | -4.409 |
| clearcut | 29 | 11.954 | 3.712 | 5.796 |
| hygiene | 37 | 18.766 | -3.065 | 0.351 |
| progressive | 39 | 14.143 | 1.050 | 2.842 |
| selection | 31 | 19.342 | -9.172 | -3.040 |
| successive | 72 | 15.457 | 0.546 | 2.860 |
| thinning | 69 | 19.251 | 0.760 | 2.620 |

## Residuals by slope class (agg_slope_mean, eval)

| slope_class | n | MAE | bias | bias_pct |
|---|---|---|---|---|
| 0-10 | 88 | 16.649 | -1.209 | 1.752 |
| 10-20 | 156 | 15.969 | -1.658 | 1.080 |
| 20-30 | 30 | 20.774 | -2.831 | 2.238 |
| missing | 29 | 16.259 | 1.498 | 2.756 |

## Real-data check (ROUGH, not a reliable score)

Rows with `exploit_cost_ron_m3_fisa` in [20, 400]: **n = 89**. Most contract features are missing in the real rows (set to NaN) and the fisa cost is a different measurement from the synthetic target, so treat this as a sanity check only.

| n | MAE | mean bias (pred - true) | median prediction | median truth |
|---|---|---|---|---|
| 89.000 | 35.201 | 20.442 | 163.734 | 144.620 |

Features all-null in these rows: `harvest_type`, `extraction_method_planned`, `mean_tree_volume_m3`, `min_wage_ron`

## Review (S4)

- **No leakage found.** Model MAE on eval (16.7) is above the noise ceiling (14.1), and the CV MAE (16.0 ± 1.4) agrees with it. The training script refuses the leakage columns, `os_key`/`group_os` and the target columns as features. No district is in both train and eval.
- **The importances match the formula.** Harvest type comes first: its base cost ranges from 120 to 165 RON/m³, the largest effect in the formula. Cable extraction (+25 %), slope, directorate, lot volume, skidding distance and tree size follow. Columns with no effect in the formula (elevation, area, resinous share) are near zero.
- **The model gets about half of the possible gain.** MAE goes from 31.3 (global median) to 16.7, where 14.1 is the best possible. Ridge does just as well (16.8). This is expected: the formula is multiplicative, so it becomes linear on a log scale, and gradient boosting has no interactions to find.
- **Eval has no slope 30+ lots.** None of the 11 eval districts are that steep, so the model is not tested on very steep terrain.
- **The real-data check overestimates.** On the 89 real rows the model predicts about +20 RON/m³ too high (median 164 vs 145). Harvest type, extraction method, tree volume and minimum wage are all null in those rows, so the model falls back to average lots, and the real Maramureș rows have a narrower spread (middle half 137–158 vs 123–174 synthetic). Do not read this number as real-world accuracy.

**Bottom line:** generation, the district split, training and evaluation all work end to end. The scores show that the model recovers the formula we wrote, not how well it predicts real prices. Next step for real use: get `harvest_type` and the extraction method out of the OCR output, then retrain on real rows with the same scripts.

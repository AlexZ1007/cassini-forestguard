# ForestGuard – Specification

Version 0.2 · 2026-11-28

ForestGuard has two product areas that share the same AOI, data lake and map:

| Module | Question it answers | Output |
|---|---|---|
| **A – Illegal trafficking detection** | *Where was forest cut without a permit, and where did the wood go?* **cut area → vehicles → deposits → next vehicles → border** | Executive dashboard of suspected illegal timber-trafficking cases, each of which can be opened and replayed ([§1A](#1a-module-a--alert-pipeline-illegal-logging--trafficking)). |
| **B – Economic potential** | *Which forest zone is the most profitable and worth investing in?* | A trained ML model scores every zone of the AOI by expected net economic value, so zones can be ranked and compared, with the drivers and uncertainty of each estimate ([§1B](#1b-module-b--economic-potential)). |

The two modules feed each other: illegal-logging activity found by Module A is an investment-risk input to Module B, and Module B's value map shows Module A where an illegal cut destroyed the most value.

This document says **what** the system must do. [ARCHITECTURE.md](ARCHITECTURE.md) says **how** it is built.

Requirement IDs (`P1.3`, `E2.1`, `F2.1`, …) are referenced from the architecture and should be referenced from code and tests.

---

## 0. Scope

**In scope**
- One area of interest (AOI) at a time, e.g. one Romanian border county (Maramureș or Suceava).
- The pipeline runs **on demand** (CLI or API call) for an AOI and a time window. It is not scheduled.
- Real Copernicus imagery and **real SUMAL permit data** (CSV); **synthetic** tachograph and toll data; deposit locations pre-generated with FlyPix AI.
- **Economic potential model** (Module B): trained on a labelled training dataset supplied by the team (D12), predicted on demand for the AOI. Training and prediction are on demand, like the alert pipeline.

**Out of scope**
- Scheduling, CRON, streaming ingestion.
- User accounts, roles, multi-tenant access.
- Module B is **decision support**, not financial or investment advice: it does not produce valuations for sale, land-price appraisals, or forecasts of timber markets beyond the price table it is given (D11).
- Non-timber revenue (tourism, carbon credits, hunting, non-wood forest products) — may come later as extra targets.
- Field apps, PDF reporting, trade statistics (may come later).
- Real personal data in the tachograph / toll layer: all vehicle and driver identifiers there are synthetic. Personal fields in the real SUMAL data (e.g. holder names, plates) are pseudonymised on import.

**Glossary**

| Term | Meaning |
|---|---|
| AOI | Area of interest: polygon the pipeline runs on |
| Window | `[t_before, t_after]`: the two image dates compared for change |
| Loss area | Polygon where forest disappeared between `t_before` and `t_after` |
| Risk zone | Loss area that is not covered by a SUMAL permit (stage 2) |
| Stop | Tachograph segment where a vehicle stood still for ≥ `STOP_MIN_DURATION` |
| Deposit | Known wood storage site (FlyPix-detected) |
| Leg | One vehicle's movement between two stops of interest |
| Journey | Chain of legs from a risk zone to its last known location (deposit or border) |
| Case | One risk zone + its journey(s) + score, shown on the dashboard |
| Cell | Square grid cell of `EP_CELL_SIZE_M` (default 500 m, i.e. 25 ha) on the EPSG:3035 grid; the unit Module B predicts on |
| Zone | Area evaluated by Module B: one cell, an administrative unit (forest district / UAT), or a polygon drawn by the user; zone values are aggregated from cells |
| Net value | Model target: expected annual net timber revenue in **EUR / ha / year** (sustainable harvest value minus harvesting and transport cost) |
| Potential score | 0–100 rank of a zone's predicted net value within the AOI, adjusted for constraints and risk |
| Driver | A feature's contribution to one prediction (SHAP value), shown so the user can see *why* a zone scores high or low |

---

## 1A. Module A – Alert pipeline (illegal logging & trafficking)

The pipeline has five stages. Each stage reads the previous stage's output and writes its own, so a stage can be re-run alone.

```
GeoTIFFs ─► [1 Detect loss] ─► loss areas
SUMAL    ─► [2 Permit check] ─► risk zones (illegal / partial / legal)
Tacho+Toll ► [3 Find vehicles] ─► candidate vehicles + routes
Deposits ─► [4 Map stops] ─► stops (deposit / border / other) + hand-offs
           [5 Journey]   ─► journeys + cases
```

### Stage 1 – Detect deforested areas

| ID | Requirement |
|---|---|
| P1.1 | Input rasters are **GeoTIFF** (Cloud-Optimised GeoTIFF preferred), all reprojected to one CRS (EPSG:3035 for area calculations) on a 10 m grid. |
| P1.2 | **Forest mask:** only pixels with tree-cover density ≥ `TCD_MIN` (default 30 %) in the Copernicus CLMS *Tree Cover Density* layer are analysed. Everything else is ignored. |
| P1.3 | **Primary detector – NDVI change:** compute NDVI = (B08 − B04)/(B08 + B04) from Sentinel-2 L2A for `t_before` and `t_after`. Cloud, shadow and snow pixels (SCL classes 3, 8, 9, 10, 11) are masked. A pixel is *loss* when `NDVI_before ≥ NDVI_FOREST_MIN` (0.6) and `ΔNDVI ≤ −NDVI_DROP` (0.25). |
| P1.4 | **Fallback detector – SAR:** when more than `CLOUD_MAX` (40 %) of the forest pixels in the AOI are masked, or the window falls in winter (Nov–Mar, snow), use Sentinel-1 GRD backscatter instead: loss when VH (dB) drops by ≥ `SAR_DROP_DB` (3 dB) between the temporal means before and after. The detector used is recorded per loss area (`method = ndvi | sar | ndvi+sar`). |
| P1.5 | Loss pixels are cleaned (morphological opening), vectorised into polygons, and polygons smaller than `MIN_AREA_HA` (0.5 ha) are dropped. |
| P1.6 | Each loss area stores: id, polygon, area (ha), `t_before`, `t_after`, method, mean ΔNDVI or ΔVH, confidence (0–1). |
| P1.7 | The NDVI-before, NDVI-after and Δ rasters are kept, so the frontend can show them during the scan animation (F2.b). |

### Stage 2 – Detect areas without permits

| ID | Requirement |
|---|---|
| P2.1 | SUMAL permits are **points** with an emission date. Each point is buffered to a circle of **200 m diameter** (100 m radius, `PERMIT_RADIUS_M`). |
| P2.2 | Only permits emitted in `[t_before − PERMIT_LOOKBACK, t_after]` are considered (`PERMIT_LOOKBACK` default 30 days). |
| P2.3 | For each loss area: `coverage = area(loss ∩ ⋃ permit circles) / area(loss)`. |
| P2.4 | Classification: `coverage ≥ 0.5` → **legal** (most likely legit); `0 < coverage < 0.5` → **partial**; `coverage = 0` → **illegal**. Thresholds are configurable. |
| P2.5 | **Illegal** and **partial** loss areas become **risk zones** and continue to stage 3. Legal areas stop here but stay visible on the map (F2.c). |
| P2.6 | Each risk zone stores the ids of the permits that touched it (may be empty) and its coverage. |

### Stage 3 – Detect possible vehicles

| ID | Requirement |
|---|---|
| P3.1 | Search tachograph data for vehicles that had a **stop** inside the risk zone buffered by `VEHICLE_MARGIN_M` (default 2 km) in any direction. |
| P3.2 | The search period is `[t_before, t_after + HAUL_GRACE]` (`HAUL_GRACE` default 7 days: wood can be removed after the image that shows the cut). |
| P3.3 | A **stop** is a run of tachograph records with speed < 3 km/h lasting ≥ `STOP_MIN_DURATION` (default 20 min). |
| P3.4 | For every matching vehicle, take its full tachograph trace from its stop at the risk zone until `JOURNEY_HORIZON` (default 5 days) later. This is the vehicle's **route**. |
| P3.5 | **Toll validation:** for each TollRo passage of the same vehicle in that period, check that the tachograph route passes within `TOLL_MATCH_M` (300 m) of the gantry within ±`TOLL_MATCH_MIN` (10 min). Store `toll_consistency = matched / total passages`. |
| P3.6 | Inconsistencies are kept as evidence, not discarded: a toll passage with no matching tachograph position, or a gap in the tachograph trace > 30 min while moving, raises the vehicle's **tamper flag**. |
| P3.7 | Each candidate vehicle stores: vehicle id, risk zone id, stop at the zone (start, end, location), route geometry, `toll_consistency`, tamper flag. |

### Stage 4 – Map stops

| ID | Requirement |
|---|---|
| P4.1 | Every stop along a candidate vehicle's route is classified: **deposit** if within `DEPOSIT_MATCH_M` (150 m) of a known deposit, **border** if it is within 1 km of a road border crossing, otherwise **other**. |
| P4.2 | **Border crossing:** in addition to stops, detect when the route geometry crosses the national border (Romania boundary). Store crossing point, time and border crossing name. |
| P4.3 | **Hand-off:** for every deposit stop (arrival time `t_a`), find other vehicles that **left** the same deposit in `[t_a, t_a + HANDOFF_WINDOW]` (default 72 h). Each one is a candidate next leg. |
| P4.4 | A hand-off is scored by time proximity (sooner = higher) and by whether the next vehicle is a timber-capable class (from the vehicle registry in the synthetic data). |

### Stage 5 – Compute the wood journey

| ID | Requirement |
|---|---|
| P5.1 | Build a directed graph: nodes = risk zone, deposits, border crossings; edges = vehicle legs, each with vehicle id, departure and arrival time, and confidence. |
| P5.2 | Journeys are paths from a risk zone where **time always moves forward** along edges. Expansion stops at a border crossing, at `MAX_HOPS` (default 4 deposits) or when confidence drops below `MIN_JOURNEY_CONF` (0.2). |
| P5.3 | Journey confidence = product of edge confidences. Edge confidence combines: stop-at-zone duration, `toll_consistency`, hand-off score. Tamper flags **raise suspicion** but not confidence. |
| P5.4 | One **case** per risk zone, holding its top-N journeys (default 3). |
| P5.5 | **Case severity** (0–100) combines: loss area (ha), classification (illegal > partial), best journey confidence, border crossing reached (+), tamper flags (+), deposit is unregistered (+). The formula is configurable and every factor is stored so the UI can explain the score. |
| P5.6 | The pipeline is deterministic: the same inputs and config produce the same cases. |

---

## 1B. Module B – Economic potential

Module B predicts the **economic potential of a forest zone** with a supervised ML model, so a user can see which zones in the AOI are most profitable and worth investing in, and why.

```
Training data (D12) ─► [E1 Features] ─► [E2 Train + validate] ─► model artifact + metrics
AOI grid           ─► [E1 Features] ─► [E3 Predict]          ─► cells: value, P10–P90, score, drivers
Zone (cell / district / drawn polygon) ─► [E4 Aggregate] ─► zone estimate ─► [E5 Rank + compare]
```

### E1 – Features

The same feature builder is used for training and for prediction, so the model always sees features computed the same way.

| ID | Requirement |
|---|---|
| E1.1 | The AOI is divided into **cells** of `EP_CELL_SIZE_M` (default 500 m) on the EPSG:3035 grid. Cells with forest share (TCD ≥ `TCD_MIN`) below `EP_MIN_FOREST_SHARE` (default 20 %) are not scored. |
| E1.2 | For every cell (and every training sample location) the feature builder computes the feature groups below from the data lake. A feature that cannot be computed is stored as missing, never silently set to 0. |
| E1.3 | **Forest stock:** mean tree-cover density (D2), forest share, broadleaf / conifer share (D9 dominant leaf type), median summer NDVI and its 3-year trend (D1), canopy height if available. |
| E1.4 | **Terrain:** mean elevation, mean slope, aspect, terrain ruggedness (D10 DEM). Slope drives harvesting cost (cable vs. ground-based). |
| E1.5 | **Access:** distance to nearest forest road / public road by road class (D7 OSM), to the nearest deposit (D6), to the nearest processing facility (D13), and road distance to the nearest border crossing (D7). |
| E1.6 | **Market:** price per m³ for the cell's species mix from the timber price table (D11); local SUMAL harvest volume per km² in the last 12 months (D5) as a market-activity proxy. |
| E1.7 | **Constraints:** share of the cell inside protected areas by protection level (D14 Natura 2000 / national & natural parks / strict reserves). |
| E1.8 | **Illegal-logging risk** (from Module A's latest run for the AOI, if any): illegal and partial loss hectares within `EP_RISK_RADIUS_M` (default 5 km), and number of cases with a border crossing within that radius. If no Module A run exists, these features are missing and the prediction is flagged `risk_unknown`. |
| E1.9 | The feature list, units and source of each feature are versioned (`feature_set_version`) and stored with every model and every prediction run. |

### E2 – Training

| ID | Requirement |
|---|---|
| E2.1 | Training data is the labelled dataset **D12**, supplied by the team as CSV (schema in §2). Only the location, reference year and label come from the file; features are always recomputed by E1 at each sample's location and reference year. |
| E2.2 | Rows with invalid geometry, missing label, label outside `[EP_LABEL_MIN, EP_LABEL_MAX]` or a location outside the AOI's raster coverage are rejected and listed in a training report. |
| E2.3 | **Model:** gradient-boosted decision trees (LightGBM, or scikit-learn `HistGradientBoostingRegressor` as fallback) predicting **net value (EUR/ha/yr)**. Three models are trained: median (P50) plus quantile models P10 and P90 for the uncertainty band. Hyper-parameters live in `config.toml`. |
| E2.4 | **Validation uses spatial block cross-validation** (blocks of `EP_CV_BLOCK_KM`, default 5 km, `EP_CV_FOLDS` default 5) so neighbouring samples never sit in both train and test. Reported metrics: R², MAE, RMSE, P10–P90 coverage, plus a baseline (mean-of-train) for comparison. |
| E2.5 | A model is **accepted** (can be marked active) only if spatial-CV R² ≥ `EP_MIN_R2` (default 0.5) and it beats the baseline MAE. A rejected model is still saved, with its report, but cannot be used for prediction. |
| E2.6 | Every trained model is stored as a versioned artifact: `model_id`, training data hash, row counts (used / rejected), feature set version, config snapshot, metrics, feature importances, training date. Exactly one model per AOI is **active**. |
| E2.7 | Training is deterministic for the same data, config and seed. |

### E3 – Prediction

| ID | Requirement |
|---|---|
| E3.1 | A prediction run takes an AOI and a model id (default: the active model) and writes, per cell: `net_value_p10/p50/p90` (EUR/ha/yr), `potential_score` (0–100), `potential_class` (low / medium / high / very high, by AOI quartiles), top-5 **drivers** (SHAP values with feature names), and flags. |
| E3.2 | **Hard constraints override the model:** cells with ≥ `EP_STRICT_PROTECTION_MAX` (default 50 %) strict protection get `potential_class = excluded`, score 0, flag `protected`; partial protection reduces the harvestable area used in E4 proportionally. |
| E3.3 | **Risk adjustment:** `potential_score` is computed from the P50 value multiplied by `(1 − risk_penalty)`, where `risk_penalty` grows with the E1.8 illegal-risk features (capped at `EP_RISK_PENALTY_MAX`, default 0.3). Both the raw and the risk-adjusted value are stored, and the penalty is shown as its own driver. |
| E3.4 | **Out-of-distribution flag:** a cell whose features fall outside the training data's range (per feature 1st–99th percentile) is flagged `extrapolated` and shown with reduced opacity in the UI. |
| E3.5 | The prediction run stores the model id, feature set version and config it used, like the alert pipeline's manifest [N2]. |

### E4 – Zone evaluation

| ID | Requirement |
|---|---|
| E4.1 | A **zone** is one cell, an administrative/forest-district polygon, or a polygon drawn by the user (max `EP_MAX_ZONE_KM2`, default 500 km²). |
| E4.2 | Zone value = harvestable-area-weighted mean of its cells' P50 (EUR/ha/yr) and the **total** expected annual value (EUR/yr = mean × harvestable ha). P10/P90 are aggregated the same way. |
| E4.3 | Zone output also includes: forest ha, harvestable ha (after E3.2), share of excluded / extrapolated cells, aggregated top drivers, Module A cases touching the zone, and a data-quality note when > 25 % of its cells are flagged. |
| E4.4 | A zone evaluation returns in < 2 s for a zone up to `EP_MAX_ZONE_KM2` on the demo AOI. |

### E5 – Ranking and comparison

| ID | Requirement |
|---|---|
| E5.1 | Ranking of the AOI's cells or administrative zones by risk-adjusted value, filterable by class, species mix, max slope, max distance to road, and "exclude zones with Module A cases". |
| E5.2 | Side-by-side comparison of 2–4 zones: value (P10/P50/P90), total EUR/yr, harvestable ha, key drivers, constraints, illegal-logging risk. |
| E5.3 | Every number shown is traceable to its cells, model id and input layers [N3]. |

---

## 2. Data sources

| ID | Source | Kind | Format in ForestGuard |
|---|---|---|---|
| D1 | **Copernicus Data Space Ecosystem (CDSE) API** – Sentinel-2 L2A (B04, B08, SCL), Sentinel-1 GRD (VV, VH) | Real | COG GeoTIFF per date |
| D2 | **Copernicus CLMS Tree Cover Density** (10 m) | Real | COG GeoTIFF |
| D3 | **Tachograph data** | Synthetic | GeoParquet, partitioned by day |
| D4 | **TollRo passages** | Synthetic | Parquet, partitioned by day |
| D5 | **SUMAL permits** (CSV export) | Real | GeoParquet |
| D6 | **Wood deposits** (pre-generated with FlyPix AI) | Pre-generated | GeoParquet |
| D7 | Romania boundary + road border crossings (OSM / Geofabrik) | Real | GeoParquet |
| D8 | Vehicle registry (id, class, capacity, country) | Synthetic | Parquet |
| D9 | **Copernicus CLMS Dominant Leaf Type** (10 m, broadleaf / conifer) — Module B | Real | COG GeoTIFF |
| D10 | **Copernicus DEM GLO-30** (elevation; slope, aspect, ruggedness derived) — Module B | Real | COG GeoTIFF |
| D11 | **Timber price table** (EUR/m³ by species group and assortment, plus harvesting and transport cost parameters) — Module B | Supplied by team | CSV → Parquet |
| D12 | **Economic potential training data** (labelled samples) — Module B | Supplied by team | CSV → GeoParquet |
| D13 | Processing facilities (sawmills, panel / pellet plants) — Module B | Real (OSM) or supplied | GeoParquet |
| D14 | Protected areas: Natura 2000 (EEA), national / natural parks, strict reserves — Module B | Real | GeoParquet |

**CSV → Parquet.** Source CSVs are converted once to (Geo)Parquet. Reason: tachograph data is large (one record per vehicle every 30–60 s) and almost every query filters by time and bounding box. Parquet is columnar, compressed, typed, and DuckDB reads it with predicate push-down, which is 10–100× faster than scanning CSV. CSV stays accepted as an **input** format.

### Minimum schemas

**D3 tachograph** — `vehicle_id, ts (UTC), lon, lat, speed_kmh, heading, driver_card_id, activity (drive|rest|work|available)`

**D4 toll** — `vehicle_id, plate, gantry_id, gantry_lon, gantry_lat, ts, road, direction`

**D5 SUMAL permit** — `permit_id, emitted_at, lon, lat, volume_m3, species, holder, vehicle_id (nullable)`. Column names are mapped from the real SUMAL CSV export on import; rows without valid coordinates or emission date are rejected and reported.

**D6 deposit** — `deposit_id, name, lon, lat, footprint (polygon, optional), registered (bool), source (flypix), confidence`

**D8 vehicle** — `vehicle_id, plate, class (log_truck|trailer|van|other), capacity_m3, country`

**D11 timber price** — `species_group (spruce|fir|pine|beech|oak|other_broadleaf|...), assortment (saw_log|pulp|firewood), price_eur_m3, valid_from, source`; cost parameters `harvest_cost_eur_m3_by_slope_class, transport_cost_eur_m3_km` live in the same file or in `config.toml`.

**D12 economic training sample** — one row per labelled location:

| Column | Type | Required | Meaning |
|---|---|---|---|
| `sample_id` | string | yes | Unique id |
| `lon`, `lat` *or* `geometry_wkt` | float / WKT (WGS84) | yes | Point (treated as the cell containing it) or polygon of the stand |
| `ref_year` | int | yes | Year the label refers to; features are computed for this year |
| `net_value_eur_ha_yr` | float | yes | **Label**: realised or appraised annual net timber value per ha |
| `area_ha` | float | no | Stand area (used as sample weight if given) |
| `standing_volume_m3_ha`, `annual_increment_m3_ha` | float | no | Kept for reporting and possible future targets; not used as features (would leak) |
| `species_mix` | string | no | e.g. `spruce:0.7;beech:0.3`; used to check D9 consistency |
| `source` | string | no | Where the label comes from (forest management plan, sale record, appraisal …) |

Rows are rejected per E2.2. Minimum recommended size: ≥ 500 samples spread over ≥ 20 CV blocks; with fewer, training runs but the report warns that metrics are unreliable.

### Synthetic data

| ID | Requirement |
|---|---|
| D-S1 | A generator script produces D3, D4, D8 for the AOI, seeded, so data is reproducible. SUMAL (D5) is **not** generated; the generator reads it. |
| D-S2 | Background traffic: realistic vehicle routes on OSM roads, including legal timber hauls that start at real SUMAL permit locations around their emission dates. |
| D-S3 | At least **3 planted scenarios** with known answers, anchored on real loss areas that stage 2 classified using the real SUMAL data: (a) illegal cut → truck → deposit → second truck → border; (b) partial-permit cut → truck → unregistered deposit; (c) illegal cut with a tachograph gap that only toll data reveals. These are the acceptance tests for the vehicle stages (3–5). |
| D-S4 | Until the real D12 dataset is delivered, a seeded generator produces a **synthetic D12** from a known formula over the E1 features (value of annual increment × species price − slope-dependent harvest cost − distance-dependent transport cost, plus noise). It is used only for tests and the demo, and every model trained on it is marked `synthetic_labels = true` in its metadata and in the UI. |

---

## 3. Backend

| ID | Requirement |
|---|---|
| B1 | **FastAPI**, Python project managed with **uv** (`pyproject.toml`, `uv.lock`). |
| B2 | Pipeline runnable from CLI: `uv run forestguard run --aoi <name> --before <date> --after <date>`, and each stage alone: `uv run forestguard stage <1..5>`. |
| B3 | Pipeline also triggerable via `POST /api/runs`; progress via `GET /api/runs/{id}` (per-stage status). Runs in a background task; no scheduler. |
| B4 | Serves the **executive dashboard** data: list of cases with severity, KPIs (total illegal ha, cases, vehicles involved, border crossings), filters (severity, classification, date). |
| B5 | Each case is viewable separately: loss area, permits checked, vehicles, journeys, stops, hand-offs, score breakdown. |
| B6 | Map data is returned as **GeoJSON** (WGS84). Rasters for the scan view are served as tiles or pre-rendered PNG overlays with bounds. |
| B7 | Responses for a case load in < 1 s for the demo AOI. |
| B8 | Module B runnable from CLI: `uv run forestguard econ train --aoi <name> --data <D12.csv>` (writes a model + training report), `uv run forestguard econ activate <model_id>`, `uv run forestguard econ predict --aoi <name> [--model <id>]`. |
| B9 | Prediction also triggerable via `POST /api/econ/runs` with progress via `GET /api/econ/runs/{id}`, in a background task like B3. Training is CLI-only in this version. |
| B10 | Serves Module B data: `GET /api/econ/models` (metrics, active flag, synthetic flag), `GET /api/econ/cells` (GeoJSON or vector tiles with value, score, class, flags), `GET /api/econ/cells/{id}` (drivers), `POST /api/econ/zones/evaluate` (polygon or zone id → E4 result), `GET /api/econ/ranking` (E5.1 with filters), `POST /api/econ/zones/compare` (E5.2). |
| B11 | Module A and B share the AOI registry, data lake and DuckDB views; Module B reads Module A's latest run read-only and never writes to it. |

Endpoint list: see [ARCHITECTURE.md §5](ARCHITECTURE.md#5-backend-api).

---

## 4. Frontend

React + TypeScript.

The top navigation switches between the two product areas: **Illegal trafficking** (F1–F3) and **Economic potential** (F4). Both use the same AOI selector and basemap, and each can show the other's layer as an optional overlay.

### F1 – Executive dashboard
| ID | Requirement |
|---|---|
| F1.1 | KPI row: illegal hectares, open cases, vehicles involved, border crossings. |
| F1.2 | Map with all loss areas coloured by classification and all case journeys as lines. |
| F1.3 | Case list sorted by severity; clicking a case opens the 3D replay (F2) or the case detail. |

### F2 – 3D investigation replay
A guided sequence that shows how a case was found. User can play, pause, step forward and back.

| ID | Step |
|---|---|
| F2.a | **Map** – AOI on a 3D terrain map. |
| F2.b | **Scan for deforestation** – sweep animation over the AOI revealing the NDVI change layer and the loss polygons. |
| F2.c | **Classify** – loss areas turn green (legal), amber (partial) or red (illegal); SUMAL permit circles appear. |
| F2.d | **Pick** – illegal / partial areas become clickable; hovering shows area, date, coverage. |
| F2.e | **Journey** – on click, the camera flies from map view to a 3D view of the journey: truck animated along the route, stops shown as markers (deposit / border / other), **change of vehicle** at a deposit shown as a distinct marker + truck swap, border crossing highlighted. |

### F3 – Single truck view (2D)
| ID | Requirement |
|---|---|
| F3.1 | Static 2D map of one vehicle's route in the selected period. **No animation.** |
| F3.2 | Shows stops (classified), toll gantries (matched / unmatched), tachograph gaps, border crossings. |
| F3.3 | Side panel: timeline table of stops and toll passages, `toll_consistency`, tamper flag. |

### F4 – Economic potential
| ID | Requirement |
|---|---|
| F4.1 | KPI row: forest ha scored, mean net value (EUR/ha/yr), total expected annual value (EUR/yr), ha in high / very high class, ha excluded by protection. Shows the active model id, its CV R², and a **"synthetic labels"** badge when D-S4 data was used. |
| F4.2 | Map: cells coloured by potential class (sequential scale), excluded cells hatched, extrapolated cells faded; optional overlays: protected areas, roads, deposits, processing facilities, Module A loss areas and cases. |
| F4.3 | Ranking list (E5.1) with filters; clicking an entry flies the map to the zone and opens its detail. |
| F4.4 | **Zone detail**: click a cell, pick an administrative zone, or **draw a polygon** → value P50 with P10–P90 band, total EUR/yr, forest / harvestable ha, top drivers as a bar chart (positive / negative), constraints, Module A cases in or near the zone, data-quality notes. |
| F4.5 | **Compare**: add 2–4 zones to a comparison tray and view them side by side (E5.2). |
| F4.6 | Model page: training metrics, spatial-CV results, feature importances, rejected training rows count, training date. |
| F4.7 | A visible note on every Module B screen that values are model estimates for decision support, not financial advice. |

---

## 5. Non-functional

| ID | Requirement |
|---|---|
| N1 | Full pipeline on the demo AOI (one county, one window) completes in < 15 min on a laptop, excluding Copernicus download time. |
| N2 | All thresholds live in one config file (`config.toml`); the run stores the config it used. |
| N3 | Every case keeps links to its evidence (raster, permit ids, tachograph segments, toll passages), so each conclusion can be traced back. |
| N4 | Runs locally with `docker compose up` (or `uv run` + `npm run dev`). |
| N5 | Module B: training on 10 000 samples completes in < 10 min and prediction for the demo AOI in < 5 min on a laptop, excluding download time. |
| N6 | Every prediction is reproducible from its stored model artifact, feature set version and config [N2]; models are never overwritten, only added. |

---

## 6. Acceptance

**Module A** is accepted when, on the real imagery + real SUMAL data with the synthetic vehicle dataset:
1. All three planted scenarios (D-S3) appear as cases, with the correct vehicles, deposits, hand-offs and border crossing.
2. Legal background hauls do **not** produce illegal cases.
3. The 3D replay (F2.a–e) and the single-truck view (F3) work for each planted case.

**Module B** is accepted when:
4. On the synthetic labels (D-S4), the trained model reaches spatial-CV R² ≥ 0.8 and its top drivers include the formula's terms (slope, species price, road distance), proving the pipeline learns a known relationship.
5. On the team-supplied training data (D12), training produces a model and report meeting E2.5, or a report that clearly explains why it was rejected.
6. Strictly protected cells are always `excluded`, whatever the model predicts (E3.2), and a zone with Module A cases shows the risk penalty as a driver (E3.3).
7. The map, ranking, zone detail with a drawn polygon, and a 3-zone comparison (F4.1–F4.5) work on the demo AOI.

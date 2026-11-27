# ForestGuard – Specification

Version 0.1 · 2026-11-27

ForestGuard finds forest areas that were cut without a permit and reconstructs where the wood went: **cut area → vehicles → deposits → next vehicles → border**. The result is an executive dashboard of suspected illegal timber-trafficking cases, each of which can be opened and replayed.

This document says **what** the system must do. [ARCHITECTURE.md](ARCHITECTURE.md) says **how** it is built.

Requirement IDs (`P1.3`, `F2.1`, …) are referenced from the architecture and should be referenced from code and tests.

---

## 0. Scope

**In scope**
- One area of interest (AOI) at a time, e.g. one Romanian border county (Maramureș or Suceava).
- The pipeline runs **on demand** (CLI or API call) for an AOI and a time window. It is not scheduled.
- Real Copernicus imagery and **real SUMAL permit data** (CSV); **synthetic** tachograph and toll data; deposit locations pre-generated with FlyPix AI.

**Out of scope**
- Scheduling, CRON, streaming ingestion.
- User accounts, roles, multi-tenant access.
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

---

## 1. Alert pipeline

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

**CSV → Parquet.** Source CSVs are converted once to (Geo)Parquet. Reason: tachograph data is large (one record per vehicle every 30–60 s) and almost every query filters by time and bounding box. Parquet is columnar, compressed, typed, and DuckDB reads it with predicate push-down, which is 10–100× faster than scanning CSV. CSV stays accepted as an **input** format.

### Minimum schemas

**D3 tachograph** — `vehicle_id, ts (UTC), lon, lat, speed_kmh, heading, driver_card_id, activity (drive|rest|work|available)`

**D4 toll** — `vehicle_id, plate, gantry_id, gantry_lon, gantry_lat, ts, road, direction`

**D5 SUMAL permit** — `permit_id, emitted_at, lon, lat, volume_m3, species, holder, vehicle_id (nullable)`. Column names are mapped from the real SUMAL CSV export on import; rows without valid coordinates or emission date are rejected and reported.

**D6 deposit** — `deposit_id, name, lon, lat, footprint (polygon, optional), registered (bool), source (flypix), confidence`

**D8 vehicle** — `vehicle_id, plate, class (log_truck|trailer|van|other), capacity_m3, country`

### Synthetic data

| ID | Requirement |
|---|---|
| D-S1 | A generator script produces D3, D4, D8 for the AOI, seeded, so data is reproducible. SUMAL (D5) is **not** generated; the generator reads it. |
| D-S2 | Background traffic: realistic vehicle routes on OSM roads, including legal timber hauls that start at real SUMAL permit locations around their emission dates. |
| D-S3 | At least **3 planted scenarios** with known answers, anchored on real loss areas that stage 2 classified using the real SUMAL data: (a) illegal cut → truck → deposit → second truck → border; (b) partial-permit cut → truck → unregistered deposit; (c) illegal cut with a tachograph gap that only toll data reveals. These are the acceptance tests for the vehicle stages (3–5). |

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

Endpoint list: see [ARCHITECTURE.md §5](ARCHITECTURE.md#5-backend-api).

---

## 4. Frontend

React + TypeScript.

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

---

## 5. Non-functional

| ID | Requirement |
|---|---|
| N1 | Full pipeline on the demo AOI (one county, one window) completes in < 15 min on a laptop, excluding Copernicus download time. |
| N2 | All thresholds live in one config file (`config.toml`); the run stores the config it used. |
| N3 | Every case keeps links to its evidence (raster, permit ids, tachograph segments, toll passages), so each conclusion can be traced back. |
| N4 | Runs locally with `docker compose up` (or `uv run` + `npm run dev`). |

---

## 6. Acceptance

The system is accepted when, on the real imagery + real SUMAL data with the synthetic vehicle dataset:
1. All three planted scenarios (D-S3) appear as cases, with the correct vehicles, deposits, hand-offs and border crossing.
2. Legal background hauls do **not** produce illegal cases.
3. The 3D replay (F2.a–e) and the single-truck view (F3) work for each planted case.

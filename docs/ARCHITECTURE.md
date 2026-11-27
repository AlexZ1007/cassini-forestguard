# ForestGuard – Architecture

This document describes how ForestGuard implements [SPECS.md](SPECS.md). Requirement IDs in brackets (e.g. `[P2.4]`) point to the spec.

ForestGuard detects illegal logging in one Romanian border county (Maramureș or Suceava) and reconstructs the timber journey: **cut area → vehicle → deposit → next vehicle → border**. It combines Copernicus imagery, SUMAL permits, tachograph and TollRo records, and FlyPix-detected wood deposits.

**Stack:** Python 3.12 + **uv** + **FastAPI** (backend & pipeline) · **DuckDB + spatial** over **GeoParquet / COG GeoTIFF** (storage) · **React + TypeScript + Vite** with **MapLibre GL + deck.gl** (frontend).

---

## 1. System diagram

```mermaid
flowchart LR
    subgraph SRC["Data sources"]
        CDSE["Copernicus Data Space API<br/>Sentinel-2 L2A, Sentinel-1 GRD"]
        TCD["CLMS Tree Cover Density"]
        TACHO["Tachograph (synthetic)"]
        TOLL["TollRo passages (synthetic)"]
        SUMAL["SUMAL permits (real, CSV)"]
        DEP["Wood deposits<br/>(pre-generated, FlyPix AI)"]
        OSM["OSM / Geofabrik<br/>RO boundary, border crossings"]
    end

    subgraph ING["Ingest"]
        DL["Copernicus downloader"]
        CONV["CSV → (Geo)Parquet converter"]
        GEN["Synthetic data generator"]
    end

    subgraph PIPE["Alert pipeline (forestguard.pipeline)"]
        S1["1 Detect loss<br/>TCD mask + NDVI / SAR"]
        S2["2 Permit check<br/>SUMAL 200 m circles"]
        S3["3 Find vehicles<br/>tachograph + toll validation"]
        S4["4 Map stops<br/>deposits, border, hand-offs"]
        S5["5 Journey + cases<br/>graph search, scoring"]
    end

    LAKE[("Data lake<br/>data/raw · data/curated · data/runs<br/>COG + GeoParquet")]
    DUCK[("DuckDB + spatial<br/>(embedded, read-only views)")]
    API["FastAPI backend"]
    WEB["React app<br/>Dashboard · 3D replay · Truck view"]
    TILES["OpenFreeMap basemap<br/>+ terrain-RGB DEM tiles"]

    CDSE --> DL --> LAKE
    TCD --> DL
    TACHO --> CONV
    TOLL --> CONV
    SUMAL --> CONV
    DEP --> CONV
    OSM --> CONV
    SUMAL -.read.-> GEN
    GEN --> CONV --> LAKE

    LAKE --> S1 --> S2 --> S3 --> S4 --> S5 --> LAKE
    LAKE --> DUCK --> API --> WEB
    TILES --> WEB
```

**In one sentence:** satellites show **where forest disappeared** → SUMAL shows **which cuts had a permit** → tachographs show **which trucks stopped there** and TollRo confirms **where they really drove** → deposits and border crossings show **where the wood went and who carried it next** → the journey graph links it into one **case** on the dashboard.

---

## 2. Repository layout

```
forestguard/
├── backend/                     # uv project
│   ├── pyproject.toml / uv.lock
│   ├── config.toml              # all thresholds [N2]
│   └── src/forestguard/
│       ├── cli.py               # `forestguard run|stage|ingest|generate` [B2]
│       ├── config.py
│       ├── ingest/
│       │   ├── copernicus.py    # CDSE download → COG
│       │   ├── convert.py       # CSV → (Geo)Parquet
│       │   └── synthetic.py     # seeded generator + planted scenarios [D-S1..3]
│       ├── pipeline/
│       │   ├── s1_loss.py
│       │   ├── s2_permits.py
│       │   ├── s3_vehicles.py
│       │   ├── s4_stops.py
│       │   ├── s5_journey.py
│       │   └── runner.py        # orchestrates stages, writes run manifest
│       ├── store/duck.py        # DuckDB connection + views over Parquet
│       └── api/
│           ├── main.py          # FastAPI app
│           ├── routes/          # cases, vehicles, runs, layers
│           └── schemas.py       # Pydantic / GeoJSON models
├── frontend/                    # Vite + React + TS
│   └── src/
│       ├── pages/Dashboard.tsx      # [F1]
│       ├── pages/Replay.tsx         # [F2]
│       ├── pages/TruckView.tsx      # [F3]
│       ├── map/                     # MapLibre + deck.gl layers
│       └── api/                     # typed client (generated from OpenAPI)
├── data/                        # git-ignored
└── docker-compose.yml
```

---

## 3. Storage

### Why files + DuckDB instead of a database server
- The pipeline is **batch, on demand, single-writer** [B3]. There is no concurrent write load that needs a server.
- The heavy data (tachograph) is append-only time series; **Parquet partitioned by day** plus DuckDB's predicate push-down gives fast `WHERE ts BETWEEN … AND ST_Intersects(…)` queries with no import step.
  - Spatial filters run in two steps: first a plain `lon/lat BETWEEN` bounding-box check (cheap, vectorised), then `ST_Intersects` only on the rows that pass.
  - Rows inside each day are sorted by `(cell, vehicle_id, ts)`, where `cell` is a coarse grid / H3 res-6 id. That keeps Parquet row-group min/max statistics tight on both location and vehicle, so a small bounding box or one vehicle reads only a few row groups.
  - Estimated latencies (not yet benchmarked, see [§8](#8-performance-targets)).
- DuckDB `spatial` provides `ST_Buffer`, `ST_Intersects`, `ST_DWithin`, `ST_Area`, so the permit check, stop matching and border detection are SQL.
- Rasters stay as **COG GeoTIFF**, read with `rasterio` / `rioxarray`.

If multi-user editing or a long-running shared server is needed later, the curated layer can be loaded into PostGIS without changing the pipeline interfaces.

### Layout

```
data/
├── raw/                          # as downloaded / as delivered (CSV accepted)
├── curated/
│   ├── rasters/{aoi}/{date}/      s2_B04.tif, s2_B08.tif, s2_SCL.tif, s1_VH.tif   (COG, EPSG:3035, 10 m)
│   ├── rasters/{aoi}/tcd.tif
│   ├── tachograph/day=YYYY-MM-DD/*.parquet   [D3]  sorted by vehicle_id, ts
│   ├── toll/day=YYYY-MM-DD/*.parquet         [D4]
│   ├── sumal_permits.parquet                 [D5]
│   ├── deposits.parquet                      [D6]
│   ├── borders.parquet  border_crossings.parquet  [D7]
│   └── vehicles.parquet                      [D8]
└── runs/{run_id}/
    ├── manifest.json            # aoi, window, config snapshot, stage status, timings [N2]
    ├── s1_ndvi_before.tif  s1_ndvi_after.tif  s1_delta.tif   [P1.7]
    ├── s1_loss_areas.parquet
    ├── s2_risk_zones.parquet
    ├── s3_candidates.parquet    s3_routes.parquet  s3_toll_checks.parquet
    ├── s4_stops.parquet         s4_border_events.parquet  s4_handoffs.parquet
    ├── s5_journeys.parquet      s5_cases.parquet
    └── overlays/                # PNG renders + bounds for the replay [B6]
```

Each stage writes only its own files, so a stage can be re-run alone [B2] and every case links back to its evidence [N3].

---

## 4. Alert pipeline

`runner.py` runs the stages in order for `(aoi, t_before, t_after)`. Each stage is a pure function `inputs → outputs` over the files above, which makes it deterministic [P5.6] and testable against the planted scenarios [D-S3].

### Stage 1 – Detect loss [P1.1–P1.7]
1. **Download** (ingest step): CDSE **Sentinel Hub Process API** (or openEO) returns Sentinel-2 L2A B04/B08/SCL and Sentinel-1 GRD VH as GeoTIFF for the AOI at both dates (best scene within ±10 days, lowest cloud). CLMS Tree Cover Density downloaded once per AOI.
2. **Forest mask:** `tcd ≥ TCD_MIN`.
3. **Detector choice:** compute masked share of forest pixels from SCL. If `> CLOUD_MAX` or the window is in winter → SAR, otherwise NDVI; `ndvi+sar` when both are available and agree.
4. **NDVI:** `rioxarray` arrays, `ΔNDVI = after − before`, threshold rule from P1.3.
5. **SAR:** temporal mean of VH (dB) over 3 scenes before / after, drop ≥ `SAR_DROP_DB`. Speckle filtered with a 5×5 Lee filter.
6. **Polygons:** `scipy.ndimage` opening → `rasterio.features.shapes` → `geopandas`, drop `< MIN_AREA_HA`. Confidence from magnitude of change and agreement of both detectors.

Libraries: `sentinelhub` / `openeo`, `rasterio`, `rioxarray`, `numpy`, `scipy`, `geopandas`, `shapely`.

### Stage 2 – Permit check [P2.1–P2.6]
One DuckDB query: buffer permits in the date window by 100 m (in EPSG:3035), union per loss area, compute `coverage`, classify `legal | partial | illegal`. Illegal and partial rows are written to `s2_risk_zones.parquet` with matched permit ids.

### Stage 3 – Find vehicles [P3.1–P3.7]
1. **Stop detection** over the tachograph partitions for `[t_before, t_after + HAUL_GRACE]`, restricted to the bounding box of all risk zones + margin: window functions on `(vehicle_id, ts)` group consecutive records with `speed < 3 km/h`; keep runs `≥ STOP_MIN_DURATION`. Stops are cached per run and reused by stage 4.
2. **Spatial join** stops ↔ `ST_Buffer(risk_zone, VEHICLE_MARGIN_M)` → candidate vehicles.
3. **Route:** the vehicle's points from the zone stop to `+JOURNEY_HORIZON`, built into a LineString with per-vertex timestamps (kept as a `ts[]` column for the 3D animation).
4. **Toll validation:** for each toll passage of the vehicle, look for a route point within `TOLL_MATCH_M` and `±TOLL_MATCH_MIN`. Gaps > 30 min while moving and unmatched passages set `tamper_flag` and are stored in `s3_toll_checks.parquet`.

### Stage 4 – Map stops [P4.1–P4.4]
1. Classify every stop on candidate routes with `ST_DWithin` against deposits (150 m) and border crossings (1 km).
2. **Border events:** intersect each route LineString with the Romania boundary; interpolate the crossing time from the vertex timestamps.
3. **Hand-offs:** for each deposit stop, query all stops (any vehicle) at the same deposit whose **end** falls in `[t_arrival, t_arrival + HANDOFF_WINDOW]`. Those vehicles' onward routes are built the same way as in stage 3 (including toll validation) and fed back into stage 4, up to `MAX_HOPS`.
4. Hand-off score = time decay (`exp(−Δt / 24 h)`) × vehicle class weight (log truck 1.0, trailer 0.8, van 0.3, other 0.1).

### Stage 5 – Journey + cases [P5.1–P5.6]
- **Graph:** `networkx.MultiDiGraph`; nodes `zone:*`, `deposit:*`, `border:*`; edges are vehicle legs with `(vehicle_id, dep_ts, arr_ts, conf)`.
- **Search:** depth-first from each risk zone, only following edges with `dep_ts ≥` previous `arr_ts`; prune below `MIN_JOURNEY_CONF`; stop at border or `MAX_HOPS`.
- **Edge confidence:** `w1·stop_duration_score + w2·toll_consistency + w3·handoff_score` (weights in `config.toml`).
- **Case:** top-N journeys per zone; severity = weighted sum of factors from P5.5, with each factor stored in `score_breakdown` (JSON) so the UI can explain it.

### Synthetic data generator [D-S1–D-S3]
`forestguard generate --aoi maramures --seed 42`:
- Loads the OSM road graph for the AOI (`osmnx`) and samples truck routes as shortest paths between deposits, villages and border crossings; emits a tachograph point every 30 s with noise.
- Places TollRo gantries on national roads/motorways in the AOI and emits passages for routes that pass them.
- Does **not** generate SUMAL permits: it reads the real `sumal_permits.parquet` and creates legal background hauls that start at permit locations around their emission dates.
- Writes the **three planted scenarios** using real loss polygons already classified by stage 2 against the real SUMAL data (illegal / partial) as starting points, plus an `expected_cases.json` used by the acceptance test.

---

## 5. Backend API

FastAPI app in `forestguard.api`. Reads the latest (or a chosen) run through DuckDB views over `data/runs/{run_id}`. Geometry is returned as GeoJSON in WGS84 [B6]. OpenAPI schema is used to generate the frontend's TypeScript client.

| Method & path | Purpose | Spec |
|---|---|---|
| `POST /api/runs` | Start a pipeline run `{aoi, before, after, stages?}` as a background task | B3 |
| `GET /api/runs` / `GET /api/runs/{id}` | List runs / per-stage status, timings, config | B3 |
| `GET /api/dashboard?run=` | KPIs + case summaries | B4, F1.1 |
| `GET /api/cases?severity=&class=&from=&to=` | Filtered case list | B4, F1.3 |
| `GET /api/cases/{id}` | Full case: zone, permits, vehicles, journeys, score breakdown | B5 |
| `GET /api/cases/{id}/journey` | Journey legs with timestamped paths, stops, hand-offs, border events (3D replay) | F2.e |
| `GET /api/layers/loss?bbox=` | Loss areas with classification (GeoJSON) | F1.2, F2.c |
| `GET /api/layers/permits?bbox=` | Permit points + 100 m circles | F2.c |
| `GET /api/layers/deposits` | Deposits | F2.e, F3.2 |
| `GET /api/layers/scan` | NDVI / Δ overlay URLs + bounds for the scan step | F2.b |
| `GET /api/vehicles/{id}/trace?from=&to=` | Route, stops, toll passages (matched/unmatched), gaps | F3 |
| `GET /static/overlays/...` | Pre-rendered PNG overlays | B6 |

---

## 6. Frontend

React + TypeScript (Vite), **MapLibre GL JS** for the base map and terrain, **deck.gl** (via `@deck.gl/mapbox` interleaved mode) for data layers, **TanStack Query** for API calls, **Recharts** for KPI charts, **Zustand** for replay state.

### F1 – Executive dashboard (`/`)
- KPI cards from `/api/dashboard`.
- 2D MapLibre map: `GeoJsonLayer` for loss areas (colour by class), `PathLayer` for journeys (width by severity).
- Case table sorted by severity → links to `/replay/{case}` and `/cases/{id}`.

### F2 – 3D replay (`/replay/{caseId}`)
A step machine (`map → scan → classify → pick → journey`) with play / pause / step controls. MapLibre with **terrain** (`raster-dem` source, pitch 60°).

| Step | Implementation |
|---|---|
| a. Map | Fly to AOI bounds, terrain on. |
| b. Scan | `BitmapLayer` with the Δ-NDVI overlay; a moving clip mask (shader extension / animated `clipBounds`) sweeps across the AOI; loss polygons fade in behind it. |
| c. Classify | Loss polygons transition colour (green / amber / red); permit circles drawn as `ScatterplotLayer` with 100 m radius. |
| d. Pick | Only illegal / partial polygons are `pickable`; hover tooltip with area, date, coverage. |
| e. Journey | `flyTo` the zone with higher pitch; `TripsLayer` animates each leg using the per-vertex timestamps; `IconLayer` for stops (deposit / border / other) and a vehicle-swap icon at hand-offs; `ColumnLayer` marks deposits in 3D; border crossing pulses. Camera follows the active truck. |

### F3 – Single truck view (`/vehicles/{id}`)
Plain 2D MapLibre, **no animation**: `PathLayer` route, stop markers by class, toll gantries (green = matched, red = unmatched), dashed segments for tachograph gaps, border crossing marker. Side panel: timeline table of stops + toll passages, `toll_consistency`, tamper flag.

---

## 7. Services

### Runtime (docker compose)

| Service | Image / tool | Role |
|---|---|---|
| `api` | `python:3.12-slim` + uv | FastAPI (uvicorn); also runs the pipeline as background tasks; mounts `data/` |
| `web` | `node` build → `nginx` | Serves the React build, proxies `/api` to `api` |
| `titiler` *(optional)* | `ghcr.io/developmentseed/titiler` | Dynamic tiles from the run's COGs, if PNG overlays are not enough |

No database server, no queue, no scheduler.

### External services and accounts

| Service | Needed for | Notes |
|---|---|---|
| **Copernicus Data Space Ecosystem** account + OAuth client (Sentinel Hub) | Sentinel-2 / Sentinel-1 download [D1] | Free; client id/secret in `.env` |
| **Copernicus Land Monitoring Service** | Tree Cover Density [D2] | One-off download per AOI |
| **FlyPix AI** | Wood deposit detection [D6] | Run offline beforehand; export GeoJSON → `convert` |
| **Geofabrik / OSM** Romania extract | Road graph for the generator, boundary, border crossings [D7] | One-off download |
| **OpenFreeMap** (or Protomaps PMTiles) | Base map tiles | No key; do not use `tile.openstreetmap.org` |
| **Terrain DEM tiles** | 3D replay [F2] | Copernicus DEM GLO-30 converted to terrain-RGB PMTiles (`rio-rgbify`), or a hosted terrain source (e.g. MapTiler, AWS Terrain Tiles) |

### Main libraries

- **Backend:** `fastapi`, `uvicorn`, `pydantic`, `duckdb` (+ `spatial`), `pyarrow`, `geopandas`, `shapely`, `rasterio`, `rioxarray`, `scipy`, `sentinelhub` or `openeo`, `networkx`, `osmnx` (generator), `typer` (CLI), `pytest`.
- **Frontend:** `react`, `vite`, `typescript`, `maplibre-gl`, `deck.gl`, `@deck.gl/mapbox`, `@tanstack/react-query`, `zustand`, `recharts`, `openapi-typescript`.

---

## 8. Performance targets

Estimates for the demo scale: ~2,000 vehicles, 1 tachograph point / 30 s, ~10 h driving per day → ~2.4 M rows/day, ~70 M rows for a 30-day window (~1.5 GB Parquet). Laptop, DuckDB, warm OS cache. **To be confirmed with a benchmark on the generated data.**

| Query | What DuckDB reads | Expected |
|---|---|---|
| One vehicle's trace for a few days (F3, `GET /vehicles/{id}/trace`) | Only those day partitions, only matching row groups | 10–100 ms |
| Points in a risk zone bbox + margin, 30-day window (stage 3 step 2) | 30 partitions, row groups pruned by `cell` | 0.1–1 s |
| Same, if the data were sorted only by `(vehicle_id, ts)` | Every row group in the window (no spatial pruning) | 1–3 s |
| Stop detection with window functions over the window (stage 3 step 1, bbox-limited) | Filtered rows, then sort by vehicle + ts | 2–10 s |
| Hand-off search at one deposit (stage 4) | Reuses cached stops table (~100k rows) | < 50 ms |

Stage 3 dominates the pipeline runtime. If it gets close to N1 (< 15 min), the fallback is to keep the stops table as a persistent derived dataset per day instead of recomputing it per run.

## 9. Build order

1. `uv init` backend, config, CLI skeleton; Vite + React skeleton; docker compose.
2. Ingest: CDSE download + TCD for the AOI; OSM boundary & crossings; deposits from FlyPix → Parquet.
3. Stage 1 on real imagery → loss areas; render overlays.
4. Import real SUMAL CSV → Parquet (column mapping, validation, pseudonymisation); run stage 2.
5. Synthetic generator (background + 3 planted scenarios) on top of the stage-2 risk zones.
6. Stages 3–5; acceptance test against `expected_cases.json` [§6 of spec].
7. API endpoints + generated TS client.
8. Dashboard (F1) → single truck view (F3) → 3D replay (F2).

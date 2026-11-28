# ForestGuard – Harvesting Cost Dataset: Construction Pipeline Specification

**Status:** draft v0.1; MVP implemented in `backend/src/forestguard/costdata` (stages 1-8, 11-13; OSM stages 9-10 not yet), see §16 · **Date:** 2026-11-28
**Scope:** how to build and version the training dataset for two regression tasks, **forestry exploitation cost (RON/m³)** and **timber transportation cost (RON/m³)**, for Romanian forest management units (UA). Model training is out of scope.

Requirement IDs in brackets (e.g. `[R-MATCH-3]`) can be referenced from code, tests and `TASKS.md`.

---

## Contents

1. [System overview](#1-system-overview)
2. [Architecture](#2-architecture)
3. [Data sources](#3-data-sources)
4. [Pipeline stages](#4-pipeline-stages)
5. [Dataset schema](#5-dataset-schema)
6. [Multi-parcel aggregation](#6-multi-parcel-aggregation)
7. [Data quality and validation](#7-data-quality-and-validation)
8. [Error handling and retries](#8-error-handling-and-retries)
9. [Storage, caching and reproducibility](#9-storage-caching-and-reproducibility)
10. [Technology stack](#10-technology-stack)
11. [ML readiness](#11-ml-readiness)
12. [Testing strategy](#12-testing-strategy)
13. [MVP roadmap](#13-mvp-roadmap)
14. [Acceptance criteria](#14-acceptance-criteria)
15. [Limitations, assumptions and open questions](#15-limitations-assumptions-and-open-questions)

---

## 1. System overview

The pipeline turns **procurement documents** (SEAP) into **economic observations** (one cost figure for one harvesting lot), links each observation to one or more **forest management units** (UA) whose polygons come from the Ministry's ArcGIS service, and enriches every UA with **terrain features** (Copernicus DEM GLO-30, processed locally) and **accessibility features** (OpenStreetMap, processed locally). Features are aggregated per observation and exported as a versioned, validated training dataset.

Design principles:

| Principle | What it means here |
|---|---|
| **Raw is immutable** | Original documents, API responses, DEM tiles and OSM snapshots are never modified. Corrections are stored as overlays. |
| **Every value is traceable** | Each extracted number carries `doc_id`, page and extraction method. Each feature row carries the input hashes and code version that produced it. |
| **Exclude, don't delete** | Uncertain rows stay in the dataset with quality flags and matching statuses; training eligibility is a derived column. |
| **Null means unknown** | Missing values are never replaced by zero. A computed zero (e.g. "no mapped road inside the UA") is a real value and is labelled as OSM-mapped-only. |
| **Entity-level caching** | Features are computed per UA, keyed by geometry hash and input versions, so new parcels never trigger a full rebuild. |
| **Local and file-based for the MVP** | GeoParquet + DuckDB, same as the rest of ForestGuard ([ARCHITECTURE.md](ARCHITECTURE.md)). No database server, no cloud APIs for terrain. |

Scale targets: MVP **200–500 observations** (≈ 500–2 000 UAs); design must scale to the **nationwide UA layer** (order of 10⁵–10⁶ polygons) without changing the data model.

---

## 2. Architecture

### 2.1 Component diagram

```mermaid
flowchart TB
    subgraph EXT["External sources"]
        SEAP["SEAP / e-licitatie.ro<br/>notices + tech. documents"]
        ODG["data.gov.ro<br/>SEAP open data (award notices)"]
        GIS["gis.mmap.ro ArcGIS REST<br/>AS_RNP_2026 FeatureServer/1"]
        AWS["AWS Open Data<br/>copernicus-dem-30m (COG)"]
        GEO["Geofabrik<br/>romania-YYMMDD.osm.pbf"]
        INS["INS (TEMPO)<br/>price indices"]
    end

    subgraph CODE["forestguard.costdata (Python package)"]
        CLI["CLI: forestguard costdata &lt;stage&gt;"]
        ORCH["Stage runner<br/>manifests, checkpoints, locks"]
        HTTP["HTTP client<br/>retry + response cache"]
        NORM["Normalizers<br/>names, numerals, species, units"]
        MATCH["Parcel matcher"]
        RAST["Raster engine<br/>GDAL VRT, warp, derivatives, zonal stats"]
        NET["OSM engine<br/>road classes, spatial index, routing graph"]
        VAL["Validators<br/>Pydantic records + dataset rules"]
        EXP["Exporter<br/>versioned datasets + data card"]
    end

    subgraph STORE["Local data lake (data/costdata)"]
        RAW[("10_raw<br/>documents, API cache, DEM tiles, PBF")]
        INT[("20–30 extracted / interim<br/>Parquet, GeoParquet")]
        DER[("40 derived rasters & networks<br/>COG, GeoParquet")]
        FEAT[("50 feature store<br/>per-UA Parquet")]
        DS[("60 datasets/&lt;version&gt;")]
        LOG[("70 logs · 80 reports")]
    end

    DUCK[("DuckDB + spatial<br/>ad-hoc queries, joins")]

    SEAP --> RAW
    ODG --> RAW
    GIS --> HTTP --> RAW
    AWS --> HTTP
    GEO --> RAW
    INS --> RAW

    CLI --> ORCH
    ORCH --> NORM & MATCH & RAST & NET & VAL & EXP
    RAW --> NORM --> INT
    INT --> MATCH --> INT
    RAW --> RAST --> DER --> FEAT
    RAW --> NET --> DER
    INT --> FEAT
    FEAT --> VAL --> EXP --> DS
    ORCH --> LOG
    INT & FEAT & DS --> DUCK
```

### 2.2 Data flow

```mermaid
flowchart LR
    D["source_document<br/>(registry)"] --> X["economic_extraction_raw<br/>(cell-level, long format)"]
    MC["manual_corrections.csv<br/>(overlay)"] --> O
    X --> O["economic_observation<br/>(normalized, 1 row per lot × price basis)"]
    O --> L["obs_ua_link<br/>(many-to-many + weights)"]
    A["ArcGIS responses<br/>(cached GeoJSON)"] --> U["forest_unit<br/>(GeoParquet, EPSG:3844)"]
    U --> L
    T["DEM tiles"] --> R["dem_3844 + derivatives<br/>(COG)"]
    R --> FT["ua_terrain"]
    U --> FT
    P["OSM PBF snapshot"] --> RD["osm_roads + road graph"]
    RD --> FA["ua_access"]
    U --> FA
    L --> AG["observation_features<br/>(aggregated)"]
    FT --> AG
    FA --> AG
    O --> J["training rows"]
    AG --> J
    PI["price_index"] --> J
    J --> V{"dataset validation"}
    V --> E1["train_exploitation.parquet"]
    V --> E2["train_transport.parquet"]
    V --> RP["validation_report.html/.json"]
```

### 2.3 Stage dependency graph

```mermaid
flowchart LR
    S1["1 Ingest"] --> S2["2 Raw storage"] --> S3["3 Normalize"] --> S4["4 Identify parcels"]
    S5["5 Fetch geometries"] --> S4
    S4 --> S6["6 Validate + reproject"]
    S5 --> S6
    S7["7 DEM acquire"] --> S8["8 Terrain features"]
    S6 --> S8
    S9["9 OSM processing"] --> S10["10 Access features"]
    S6 --> S10
    S8 --> S11["11 Integrate"]
    S10 --> S11
    S4 --> S11
    S11 --> S12["12 Validate dataset"] --> S13["13 Export + version"]
```

Stages 5, 7 and 9 are independent of the economic data and can run in parallel. Stage 5 runs **before** stage 4's final match because matching is done locally against downloaded polygons (see §4.4).

---

## 3. Data sources

### 3.1 Economic data – SEAP

| Item | Detail |
|---|---|
| Origin | SEAP / e-licitatie.ro procedures for forestry exploitation services published by forestry directorates (DS) of Romsilva and other administrators; award notices also in the SEAP open-data dumps on data.gov.ro. |
| Documents | Contract/participation notices, technical specifications (*caiet de sarcini*), price annexes, APV extracts (*act de punere în valoare*), award notices. PDF (text or scanned), DOCX, XLS(X), HTML. |
| Fields | DS, OS, UP, UA, APV id, harvest year, area, volume (gross/net), species composition, harvest type, mean tree volume, extraction distance, estimated exploitation tariff, estimated transport tariff, transport distance, total estimated value, awarded value. |
| Granularity | Usually one procedure → several lots → one or more APVs per lot → one or more UAs per APV. |
| Known problems | Scanned tables, merged cells, inconsistent headers (*tarif exploatare*, *preț unitar*, *lei/mc*), mixed VAT treatment, totals mixed with unit prices, multi-page tables, RON vs EUR, comma decimal separators, OCR confusions (`I`/`l`/`1`, `O`/`0`). |

**Price basis must always be explicit** `[R-ECO-1]`. Every cost value is tagged with exactly one of:

| `price_basis` | Meaning | Use |
|---|---|---|
| `estimated_tariff` | Authority's estimate in the tender documents (*valoare estimată*, *tarif de pornire*). | Primary target for the MVP: available for every procedure, set before the tender. |
| `awarded_price` | Price in the award notice / contract. | Secondary target, separate model or separate column. Never mixed with estimated tariffs in one target column. |
| `actual_cost` | Real operational cost (from operators or accounting). | Not expected from SEAP. Reserved; only filled from separate sources. |

Award information (winner, number of bids, awarded value) is stored but is **never** a feature (see §11.3).

### 3.2 Forest parcel geometries – ArcGIS REST

Endpoint: `https://gis.mmap.ro/server/rest/services/Hosted/AS_privat_stat_2017_2026_gdb/FeatureServer/1/query`, layer `AS_RNP_2026`.

Attributes: `objectid`, `directie`, `ocol`, `up`, `ua`, `spr`, `an`, `SHAPE__Length`, `SHAPE__Area`. Natural key: (`directie`, `ocol`, `up`, `ua`), with `an` as vintage.

Standard request parameters: `where`, `outFields=*`, `returnGeometry=true`, `outSR=4326`, `f=geojson`, plus `orderByFields=objectid`, `resultOffset`, `resultRecordCount` for pagination.

**Retrieval strategy `[R-GIS-1]`:** download **whole forestry districts** (`where=ocol='…'`, or `directie='…'` for the DS) into a local cache, then match UAs locally. Per-UA remote queries are avoided because naming inconsistencies (diacritics, numerals, spacing) make exact SQL filters fail silently, and because one district download serves every later observation in it. A first call per district with `returnCountOnly=true` gives the expected feature count; pagination continues while `exceededTransferLimit=true` and stops when the count is reached. The full layer can be downloaded the same way for nationwide processing.

Pre-implementation checks (§15.3): the service's `maxRecordCount`, whether the layer is published with other vintages (the service name covers 2017–2026), the native spatial reference, and the meaning and unit of `spr`. `SHAPE__Area`/`SHAPE__Length` on hosted services are usually in the native projection's units (for Web Mercator, ~2× too large at Romanian latitudes), so **areas are always recomputed** in the working CRS; source values are kept for comparison only.

### 3.3 Topography – Copernicus DEM GLO-30

| Item | Detail |
|---|---|
| Source | AWS Open Data bucket `copernicus-dem-30m`, Cloud-Optimized GeoTIFF, public HTTPS/S3 without credentials. Tile name pattern `Copernicus_DSM_COG_10_N{lat}_00_E{lon}_00_DEM.tif`. |
| Coverage | Romania ≈ 43.6–48.3 °N, 20.2–29.8 °E → at most 6 × 10 one-degree tiles (some are sea-only and do not exist). |
| Grid | 1 × 1 arc-second (≈ 30 m × 21 m at 46 °N), EPSG:4326, heights in metres relative to EGM2008. |
| Nature | **Digital Surface Model**: heights include canopy and buildings (TanDEM-X X-band, acquisitions 2011–2015). |
| Not used | Copernicus Statistical API, Sentinel Hub. All processing is local `[R-DEM-0]`. |

### 3.4 Infrastructure – OpenStreetMap

| Item | Detail |
|---|---|
| Source | Geofabrik Romania extract, **dated file** (`romania-YYMMDD.osm.pbf` from the archive), never "latest", so a dataset version always names one snapshot `[R-OSM-0]`. |
| Used tags | `highway`, `tracktype`, `surface`, `smoothness`, `access`, `motor_vehicle`, `hgv`, `maxweight`, `service`, `name`, `ref`, `bridge`, `ford`, `seasonal`. |
| Caveat | OSM coverage of forest roads is incomplete and uneven. A missing road is **unknown**, not absent `[R-OSM-1]`. The snapshot is also more recent than many harvests (roads built later appear). |

### 3.5 Reference data (manually curated, versioned in git)

| File | Content |
|---|---|
| `ds_aliases.csv`, `os_aliases.csv`, `up_aliases.csv` | Raw spellings → canonical names, incl. renamed/merged districts and validity years. |
| `species_codes.csv` | Romanian species abbreviations (`MO`, `BR`, `FA`, `GO`, `ST`, `CA`, `DT`, `DM`, …) → species, group (resinous, beech, oak, other hardwood, softwood broadleaf). |
| `harvest_types.csv` | Raw treatment names (*tăieri rase, progresive, succesive, grădinărite, de conservare, de igienă, accidentale, rărituri, curățiri*) → enum. |
| `price_index.csv` | INS consumer price index (annual average, optionally monthly) and any alternative deflator, with series id and retrieval date. |
| `min_wage.csv` | National gross minimum wage by year (optional exogenous feature, known in advance). |

---

## 4. Pipeline stages

Every stage is a function `run(ctx) -> StageResult` with the same contract `[R-STG-1]`:

- reads only declared inputs, writes only to its own output directory;
- writes outputs to a temp path and renames atomically when complete;
- writes `_manifest.json` (stage name, code version, config hash, input hashes, row counts, start/end, status);
- is **skipped** when the manifest's input hashes, config hash and code version match the current ones (idempotence);
- processes entities in **batches** (documents, districts, UA chunks), checkpointing each batch so a crash resumes at the last finished batch;
- sends per-record failures to a `_quarantine.parquet` with an error code; only systemic errors (config, schema, network circuit breaker) fail the stage.

### Stage 1 – Economic data ingestion

| | |
|---|---|
| **Purpose** | Register procurement documents and extract table cells into a long-format raw table. |
| **Inputs** | Files dropped into `10_raw/seap/inbox/` (manual or semi-automatic download), optional SEAP open-data CSVs. |
| **Outputs** | `source_document` rows; `economic_extraction_raw.parquet` (one row per extracted cell/field with page, bounding box, method, confidence). |
| **Process** | (1) hash file → `doc_id`; (2) detect type: text PDF, scanned PDF, DOCX, XLSX, HTML; (3) text PDF → table extraction (pdfplumber); scanned PDF → OCR (Tesseract `ron`, via OCRmyPDF) then table extraction; XLSX/DOCX → direct parsing; (4) header mapping via a synonym dictionary (`header_synonyms.yaml`) to canonical field names; (5) unmapped headers are logged, not dropped. |
| **Human in the loop** | For 200–500 observations, a review sheet (`review/<doc_id>.csv`) is generated for low-confidence cells; reviewer edits go to `manual_corrections.csv` (overlay keyed by `doc_id`+field+row), never to the raw table. |
| **Dependencies** | None. |
| **Failure handling** | Unreadable/encrypted file → quarantined with `ING_UNREADABLE`; OCR confidence below threshold → cells kept with `ocr_low_confidence` flag; unknown layout → `ING_NO_TABLE`, document listed for manual extraction. |

### Stage 2 – Raw data storage

| | |
|---|---|
| **Purpose** | Make every raw input immutable and addressable. |
| **Inputs** | Inbox files, HTTP responses, DEM tiles, OSM PBF, reference CSVs. |
| **Outputs** | Content-addressed files in `10_raw/…` (`<sha256>.<ext>`), registry tables (`source_document.parquet`, `http_cache_index.parquet`, `dem_tiles.parquet`, `osm_snapshots.parquet`). |
| **Process** | Copy, hash, record origin URL, retrieval time, size, MIME type; set read-only attribute; duplicates (same hash) are recorded once with multiple origins. |
| **Failure handling** | Hash mismatch on re-read → `RAW_CORRUPT`, stage fails (integrity is not negotiable). Disk full → stage fails before rename, no partial files. |

### Stage 3 – Data normalization

| | |
|---|---|
| **Purpose** | Turn raw cells into typed, unit-consistent observations. |
| **Inputs** | `economic_extraction_raw`, `manual_corrections.csv`, reference tables. |
| **Outputs** | `economic_observation.parquet`, `economic_observation_ua_refs.parquet` (raw UA references before matching). |
| **Process** | See normalization rules below. Every record is validated with a Pydantic model; failures go to quarantine with the field and reason. |
| **Dependencies** | Stage 1, reference data. |
| **Failure handling** | Unparseable numbers → null + `parse_error:<field>` flag (never zero); unit unknown → null + `unit_unknown`; observation without any cost value → kept with `no_target`, ineligible for training. |

**Normalization rules `[R-NORM-*]`:**

1. **Text keys** (`ds`, `os`, `up`, `ua`, names): Unicode NFC → map cedilla letters to comma-below (`ş→ș`, `ţ→ț`, `Ş→Ș`, `Ţ→Ț`) → trim, collapse whitespace → strip prefixes (`Direcția Silvică`, `DS`, `Ocolul Silvic`, `O.S.`, `OS`, `UP`, `U.P.`) → for the **match key** additionally casefold and remove diacritics. The display form keeps diacritics.
2. **UP numbers**: Roman ↔ Arabic (`IV` ↔ `4`) to a canonical integer `up_num`, keeping the optional UP name (`UP IV Valea Rea` → `up_num=4`, `up_name='valea rea'`). OCR confusions (`l`, `1`, `I`) are resolved only when the result is a valid numeral and exists in the district.
3. **UA codes**: remove internal spaces, uppercase letters, keep numeric part + letter suffix + sub-index (`12 a` → `12A`, `45 b1` → `45B1`); split lists (`12A, 12B, 13`, `12A-12C` only when the range is explicit).
4. **Numbers**: Romanian formatting (`1.234,56` → `1234.56`), detect thousands vs decimal separators per column, strip currency/unit suffixes into separate fields.
5. **Units**: volume to m³ (`mc`, `m.c.`, `m3`), area to ha (`ha`, `mp`/m² ÷ 10 000), distance to m (extraction) and km (transport), money to RON (EUR converted with the BNR rate on the price reference date and flagged `fx_converted`).
6. **VAT**: normalized to **excluding VAT**; when the document is ambiguous, `vat_status='unknown'` and flag `vat_unknown`.
7. **Unit price vs total**: if a value labelled as tariff is > 50 × the plausible range or equals total value ÷ volume within 1 %, it is reclassified and flagged `reclassified_total`.
8. **Species composition** (`6FA 3BR 1DT`, `FA60 BR30 DT10`, percentages or tenths) → shares per species group summing to 1 (± 0.02), else flag `species_sum_mismatch`.
9. **Harvest type** → enum via `harvest_types.csv`; unknown → `other` + raw text kept.
10. **Dates/years**: harvest year from APV or document; publication date from notice; `price_reference_date` = estimate date if stated, else publication date (flag `price_date_inferred`).

### Stage 4 – Forest parcel identification

| | |
|---|---|
| **Purpose** | Resolve each raw UA reference to exactly one `forest_unit` (or an explicit failure status). |
| **Inputs** | `economic_observation_ua_refs`, `forest_unit` (stage 6), alias tables. |
| **Outputs** | `obs_ua_link.parquet` (status, method, score, candidates), `match_review.csv` for ambiguous cases. |
| **Dependencies** | Stages 3, 5, 6. |
| **Failure handling** | No exceptions for missing parcels: every reference ends with a `match_status`. |

**Matching cascade `[R-MATCH-*]`** (first rule that yields exactly one candidate wins):

| Step | Method | Status on success |
|---|---|---|
| 1 | Exact match on normalized key (`ds_key`, `os_key`, `up_num`, `ua_key`) | `exact` |
| 2 | Alias tables applied to DS/OS/UP, then exact | `alias` |
| 3 | UA without sub-index (`45B1` → `45B`) or with sub-index added when only one exists | `ua_relaxed` |
| 4 | String similarity on OS/UP name (Jaro-Winkler ≥ 0.92) restricted to the same DS, UA exact | `fuzzy_accepted` (score 0.92–1) |
| 5 | Similarity 0.80–0.92, or several candidates | `fuzzy_review` / `ambiguous` → review sheet |
| 6 | Reviewer decision recorded in `manual_matches.csv` | `manual` |
| – | Nothing found | `not_found` (sub-reason: `district_not_in_layer`, `up_not_found`, `ua_not_found`) |

**Duplicates** (several polygons for one key): if they share `an`, they are parts of one unit → dissolved into one MultiPolygon (`dup_dissolved`); if they differ in `an`, choose the vintage closest to the harvest year, preferring the one in force at harvest time, and record `vintage_choice`. Remaining ties → `ambiguous`.

**Plausibility check after matching** `[R-MATCH-7]`: APV area must not exceed the UA area by more than 10 % (`area_apv_gt_ua`), and the sum of APV areas over linked UAs must be within the summed UA area. Failures downgrade `exact`/`alias` to `match_suspect`.

### Stage 5 – ArcGIS geometry retrieval

| | |
|---|---|
| **Purpose** | Download and cache UA polygons for every district referenced (MVP) or the whole layer (nationwide). |
| **Inputs** | List of (DS, OS) from stage 3 (or `--all`), layer URL, config. |
| **Outputs** | Cached responses `10_raw/arcgis/<query_hash>.geojson.gz`, `arcgis_fetch_log.parquet` (query, page, count, status, hash). |
| **Process** | Distinct-value query (`returnDistinctValues=true`, `outFields=directie,ocol`, `returnGeometry=false`) to learn the exact spelling of districts → resolve each needed district against this list (same normalizer) → count query → paginated feature queries ordered by `objectid` → validate each page (GeoJSON parses, features have geometry, `objectid` unique) → store. |
| **Dependencies** | Stage 3 (district list) for MVP; none for full download. |
| **Failure handling** | See §8: retry with backoff, ArcGIS JSON errors returned with HTTP 200 detected and retried, page count mismatch → re-fetch district, persistent failure → district marked `fetch_failed` and all its references end as `not_found/district_fetch_failed` (distinct from "not in layer"). |

### Stage 6 – Geometry validation and reprojection

| | |
|---|---|
| **Purpose** | Produce clean, metric, analysis-ready polygons. |
| **Inputs** | Cached GeoJSON. |
| **Outputs** | `forest_unit.parquet` (GeoParquet, EPSG:3844), `geometry_issues.parquet`. |
| **Process** | (1) parse; enforce EPSG:4326 axis order (lon, lat); (2) `is_valid` check → `make_valid` (Shapely 2), keep only polygonal parts; (3) drop slivers < 1 m²; (4) promote to MultiPolygon; (5) reproject to **EPSG:3844 (Stereo 70)** with a **pinned PROJ transformation** (string stored in the manifest); (6) compute area, perimeter, compactness, parts count, centroid and representative point; (7) compare recomputed area with `spr` and `SHAPE__Area` (§7); (8) compute `geom_hash` = SHA-256 of normalized WKB (coordinates rounded to 0.01 m) — the cache key for all features. |
| **Why EPSG:3844** | National conformal projection with low scale error over Romania (< ~0.05 %), one CRS for the whole country (UTM would split Romania between zones 34N and 35N). Areas from it are accurate enough for features; EPSG:3035 (LAEA, equal-area) is an acceptable alternative and the choice is a config value. |
| **Failure handling** | Empty or non-repairable geometry → `geom_invalid`, row kept without geometry, features null; coordinates outside Romania's bbox → `crs_suspect`; repaired geometries flagged `geom_repaired` with area change %. |

### Stage 7 – DEM acquisition and caching

| | |
|---|---|
| **Purpose** | Have every DEM tile needed for the area of interest locally, verified. |
| **Inputs** | AOI = union of district bounding boxes (MVP) or Romania boundary, buffered by **≥ 5 km** (for neighbourhood derivatives and local relief). |
| **Outputs** | `10_raw/dem/glo30/<tile>.tif`, `dem_tiles.parquet` (tile, URL, size, ETag, SHA-256, status: `ok`/`absent`/`failed`). |
| **Process** | Compute 1°-tile ids intersecting AOI → for each missing tile HEAD then GET over HTTPS (resumable, `Range` requests) → verify it opens with Rasterio and has expected CRS/resolution → record. A tile returning 404 is recorded as `absent` (sea/outside coverage), not as an error. |
| **Failure handling** | Retry with backoff; partial downloads stay as `.part` and resume; checksum mismatch → delete and re-download once, then fail tile. Missing tiles produce NoData in the mosaic and are reported per UA (§7). |

### Stage 8 – Terrain feature extraction

**8a. Raster preparation (once per DEM version)**

1. Build a **VRT** from all tiles (`gdalbuildvrt`).
2. Warp to EPSG:3844, **30 m** grid aligned to a fixed origin, bilinear resampling, Float32, NoData = −9999, output as tiled COG (`dem_3844.tif`). For nationwide coverage this is ≈ 20 000 × 17 000 px (~1.4 GB), processed in windows.
3. **Before any clipping**, compute derivative rasters on the full mosaic using **windowed processing with a halo** equal to the largest kernel radius, so tile and window edges never create artifacts `[R-DEM-2]`:

| Raster | Method |
|---|---|
| `slope_deg` | Horn (1981) 3×3 finite differences in metric CRS. |
| `aspect_deg` | Horn; flat cells (slope < 1°) → NoData for aspect. Stored also as `northness = cos(aspect)` and `eastness = sin(aspect)`. |
| `tri` | Riley et al. (1999): square root of the sum of squared differences between the centre cell and its 8 neighbours (m). |
| `tpi_r300` | Elevation minus mean elevation in an annulus 60–300 m (m). Optional `tpi_r1000` for landform scale. |
| `relief_r1000` | Max − min elevation within a 1 km circular window (m). |
| `slope_deg_smooth` | Slope computed on a 3×3 (90 m) mean-filtered DEM – less sensitive to canopy steps (see DSM note). |

4. Cells adjacent to NoData get NoData in all derivatives (no extrapolation).

**8b. Zonal statistics (per UA, incremental)**

- Inputs: `forest_unit` rows whose (`geom_hash`, `dem_version`, `terrain_version`) are not yet in the feature store.
- Method: coverage-weighted zonal statistics (exactextract) so small UAs (a 2 ha UA is only ~22 cells) are not biased by pixel-centre rules; rasterstats with `all_touched=False` is the fallback.
- Additionally computes "interior" stats on the UA eroded by 30 m to reduce forest-edge effects.
- Output: `50_features/ua_terrain/part-<batch>.parquet`.

**DSM handling `[R-DEM-3]`.** GLO-30 includes canopy height (20–35 m in mature stands). Inside a homogeneous stand this shifts elevation but changes slope little; at stand edges, clearings and roads it creates false steep steps and inflates TRI. Mitigations: interior stats, smoothed-slope variant, a `dem_surface_type='DSM'` column on every row, and an `edge_cell_fraction` quality indicator. Elevation is treated as an approximate value (expected bias +10…+30 m in forest). The pipeline keeps the DEM path configurable so a bare-earth DTM (e.g. national LiDAR, if it becomes available) can replace it with a new `dem_version`.

| Failure | Handling |
|---|---|
| UA outside DEM coverage | All terrain features null, `nodata_fraction = 1`, flag `dem_no_coverage`. |
| `nodata_fraction > 0.2` | Features computed on valid cells, flag `dem_partial` (warn); `> 0.5` → `dem_insufficient` (exclude). |
| UA smaller than 1 cell | Features from cell(s) touched, flag `ua_smaller_than_cell`. |

### Stage 9 – OSM infrastructure processing

| | |
|---|---|
| **Purpose** | Turn one OSM snapshot into a classified road layer and a routable graph. |
| **Inputs** | `romania-YYMMDD.osm.pbf`. |
| **Outputs** | `40_derived/osm/<snapshot>/roads.parquet` (GeoParquet, EPSG:3844, one row per way segment with class columns), `graph_nodes.parquet`, `graph_edges.parquet`, `osm_stats.json`. |
| **Process** | (1) filter `highway=*` ways (osmium `tags-filter` or GDAL OSM driver); (2) drop non-vehicle classes (`footway`, `path`, `cycleway`, `bridleway`, `steps`, `construction`, `proposed`, `abandoned`, `razed`); (3) classify (below); (4) reproject; (5) build an undirected graph split at shared nodes (edge length in m, attributes class/surface/access); (6) label connected components and whether each touches the public network. |
| **Failure handling** | PBF checksum (Geofabrik `.md5`) mismatch → abort; malformed ways → skipped and counted; memory pressure → process per DS bbox (+20 km buffer) instead of the whole country. |

**Road classes `[R-OSM-2]`:**

| Class column | Rule |
|---|---|
| `is_forest_road` | `highway=track`; or `highway∈{service, unclassified}` with `access`/`motor_vehicle` ∈ {`forestry`, `agricultural;forestry`}; or name/ref matching `^(DF\b\|drum(ul)? forestier)` (case-insensitive). |
| `is_public_road` | `highway` ∈ {motorway, trunk, primary, secondary, tertiary, unclassified, residential, living_street, *_link} and `access` ∉ {no, private, forestry}. |
| `is_service_road` | `highway=service` not already forest road. |
| `is_paved` | `surface` ∈ {asphalt, paved, concrete, concrete:plates, concrete:lanes, paving_stones, sett}; if `surface` is missing and highway ∈ {motorway…tertiary}: paved with `paved_inferred=true`; otherwise null (unknown), **not** false. |
| `tracktype_grade` | `grade1…grade5` → 1…5, null if missing. |
| `is_restricted` | `access`/`motor_vehicle`/`hgv` ∈ {no, private, forestry, destination} or `maxweight` < 20 t. |

### Stage 10 – Accessibility feature extraction

Per UA (incremental, keyed by `geom_hash` + `osm_snapshot` + `access_version`), using an STRtree spatial index over `roads.parquet`:

| Feature family | Method |
|---|---|
| Straight-line distances | Boundary → nearest road of each class (0 if intersecting); centroid → nearest road (centroid flagged when outside the polygon; representative point used as an alternative). |
| Length inside UA | Total length of road segments clipped to the UA, by class. |
| Buffer densities | Road length (by class) within rings of 500 m, 1 km, 2 km around the UA boundary ÷ ring area (m/ha). |
| Network distances | Snap the UA to the nearest graph node of any road (snap distance recorded), Dijkstra to the nearest node of class *public*, *paved*, *primary-or-higher*; result in m. Detour index = network ÷ straight-line distance. |
| Connectivity | Nearest road's component connects to the public network (bool), component size, intersection density in 1 km buffer (nodes with degree ≥ 3 per km²), dead-end ratio. |
| Completeness indicator | Forest-road density in a 5 km buffer ÷ median of the DS → `osm_completeness_ratio`; low values flag `osm_sparse_area`. |

Straight-line and network distances are separate columns and never substitute for each other `[R-OSM-3]`. Routing runs on a regional graph (DS bbox + 20 km); a route that reaches the graph edge is flagged `route_truncated`. No route found → network distance null + `no_network_path`, never a large sentinel value.

Transport *destination* (sawmill, depot) is usually unknown, so the network distances above are **access** proxies, not the haul distance. If a document states the destination or transport distance, that value is stored on the observation (`transport_distance_km_doc`) and kept separate from OSM-derived values.

### Stage 11 – Economic and geographical data integration

| | |
|---|---|
| **Purpose** | One row per observation with aggregated UA features. |
| **Inputs** | `economic_observation`, `obs_ua_link`, `ua_terrain`, `ua_access`, `price_index`, `min_wage`. |
| **Outputs** | `observation_features.parquet`, `training_base.parquet` (observation + features + targets + flags). |
| **Process** | Join links to UA features → aggregate (§6) → deflate targets → derive eligibility → attach split ids (§11.4). Implemented as DuckDB SQL over Parquet for transparency. |
| **Failure handling** | Observation with no matched UA → features null, `no_geometry` flag; partial match → aggregate over matched UAs, `matched_area_fraction` < 1 flagged `partial_match`. |

### Stage 12 – Dataset validation

Runs all rules of §7 on `training_base`, plus schema checks (column set, types, nullability, ranges) against the schema definitions in code. Outputs `80_reports/<run_id>/validation_report.json` and a readable HTML/Markdown summary (counts per flag, per match status, per DS; feature distributions; correlation of targets with year). **Blocking** rules fail the stage; **warning** rules only add flags.

### Stage 13 – Dataset export and versioning

| | |
|---|---|
| **Outputs** | `60_datasets/<version>/`: `train_exploitation.parquet`, `train_transport.parquet`, `observations_all.parquet` (incl. ineligible rows), `forest_unit_features.parquet`, `schema.json`, `manifest.json`, `DATACARD.md`, `validation_report.json`. |
| **Version id** | `cd-<YYYYMMDD>-<8-char hash of manifest inputs>`; identical inputs → identical id and byte-identical files (sorted rows, fixed Parquet writer settings) `[R-VER-1]`. |
| **Manifest** | Code commit, config hash, hashes of every input artifact (document registry, ArcGIS cache index, DEM version, OSM snapshot, reference tables), row counts, exclusion counts by reason. |
| **Failure handling** | Export only after a passing stage 12; existing version directories are never overwritten. |

---

## 5. Dataset schema

Conventions: types are Arrow types; `geometry` = WKB in GeoParquet. **Role**: `ID` identifier, `F` feature (available at inference), `F*` feature with caveat, `T` target, `Q` quality indicator, `M` metadata/provenance, `X` stored but **blocked from features** (leakage). "Range" is the hard validation range; soft ranges for economic values are in §7.

### 5.1 `source_document`

| Column | Type | Unit | Source | Method | Null | Range | Role |
|---|---|---|---|---|---|---|---|
| `doc_id` | string | – | file bytes | SHA-256 hex | no | 64 hex chars | ID |
| `seap_procedure_id` | string | – | document / notice | parsed notice number | yes | – | M |
| `notice_type` | string (enum) | – | SEAP | `contract_notice`, `award_notice`, `tech_spec`, `apv`, `price_annex`, `other` | no | enum | M |
| `contracting_authority` | string | – | notice | normalized name | yes | – | M |
| `publication_date` | date | – | notice | parsed | yes | 2007-01-01 … today | M |
| `file_format` | string (enum) | – | file | detection | no | `pdf_text`, `pdf_scan`, `docx`, `xlsx`, `html`, `csv` | M |
| `page_count` | int32 | pages | file | parser | yes | 1–2000 | M |
| `origin_url` | string | – | download | recorded | yes | URL | M |
| `retrieved_at` | timestamp[UTC] | – | pipeline | clock | no | – | M |
| `raw_path` | string | – | pipeline | content-addressed path | no | – | M |

### 5.2 `economic_extraction_raw` (long format, one row per extracted field)

| Column | Type | Unit | Source | Method | Null | Range | Role |
|---|---|---|---|---|---|---|---|
| `extract_id` | string | – | pipeline | hash(doc_id, page, table, row, col) | no | – | ID |
| `doc_id` | string | – | 5.1 | FK | no | – | ID |
| `page` | int32 | – | parser | – | yes | ≥ 1 | M |
| `table_idx`, `row_idx`, `col_idx` | int32 | – | parser | – | yes | ≥ 0 | M |
| `bbox` | list<float64>[4] | PDF points | parser | – | yes | – | M |
| `header_raw` | string | – | document | verbatim | yes | – | M |
| `field_canonical` | string | – | header mapping | synonym dictionary | yes (unmapped) | known field names | M |
| `value_raw` | string | – | document | verbatim | yes | – | M |
| `extraction_method` | string (enum) | – | pipeline | `pdf_table`, `ocr_table`, `xlsx`, `docx`, `manual` | no | enum | M |
| `ocr_confidence` | float32 | 0–1 | OCR | mean word confidence | yes | 0–1 | Q |
| `extractor_version` | string | – | code | package version + git sha | no | – | M |

### 5.3 `economic_observation` (one row per lot/APV × price basis × document)

Grain: one cost figure for one harvesting unit (APV or lot) from one document and price basis. Re-tenders of the same APV produce separate rows linked by `apv_key` (dedup in §7).

| Column | Type | Unit | Source | Method | Null | Range | Role |
|---|---|---|---|---|---|---|---|
| **Identifiers** | | | | | | | |
| `obs_id` | string | – | pipeline | hash(doc_id, lot_id, apv_id_norm, price_basis) | no | – | ID |
| `doc_id` | string | – | 5.1 | FK | no | – | ID |
| `seap_procedure_id` | string | – | 5.1 | copy | yes | – | ID |
| `lot_id` | string | – | document | parsed lot number | yes | – | ID |
| `apv_id_raw` / `apv_id_norm` | string | – | document | verbatim / trimmed, upper, no spaces | yes | – | ID |
| `apv_key` | string | – | pipeline | `os_key\|apv_id_norm\|harvest_year` | yes | – | ID |
| `ds_raw`, `os_raw`, `up_raw` | string | – | document | verbatim | yes | – | M |
| `ds_key`, `os_key` | string | – | normalizer | §4 rule 1 | yes | – | ID |
| `up_num` | int16 | – | normalizer | Roman/Arabic → int | yes | 1–99 | ID |
| `ua_refs_raw` | string | – | document | verbatim UA list | yes | – | M |
| **Temporal** | | | | | | | |
| `harvest_year` | int16 | year | APV / document | parsed; else publication year, flagged `harvest_year_inferred` | yes | 2005 – current+2 | F |
| `publication_date` | date | – | 5.1 | copy | yes | – | M |
| `price_reference_date` | date | – | document | estimate date, else publication date | yes | – | M |
| **Forestry characteristics** | | | | | | | |
| `apv_area_ha` | float64 | ha | APV | parsed, unit-normalized | yes | 0.01–1 000 | F |
| `volume_gross_m3` | float64 | m³ | APV | parsed | yes | 0.5–200 000 | F |
| `volume_net_m3` | float64 | m³ | APV | parsed | yes | 0.5–200 000, ≤ gross | F |
| `volume_per_ha_m3` | float64 | m³/ha | derived | gross ÷ area | yes | 0.1–1 500 | F |
| `mean_tree_volume_m3` | float64 | m³/tree | APV | parsed (*volum mediu pe arbore*) | yes | 0.005–15 | F |
| `n_trees` | int32 | trees | APV | parsed | yes | 1–10⁶ | F |
| `species_composition_raw` | string | – | APV | verbatim | yes | – | M |
| `share_resinous` | float32 | fraction | derived | species parser | yes | 0–1 | F |
| `share_beech` | float32 | fraction | derived | species parser | yes | 0–1 | F |
| `share_oak` | float32 | fraction | derived | species parser | yes | 0–1 | F |
| `share_other_hardwood` | float32 | fraction | derived | species parser | yes | 0–1 | F |
| `share_softwood_broadleaf` | float32 | fraction | derived | species parser | yes | 0–1 | F |
| `dominant_species` | string | code | derived | max share | yes | species codes | F |
| `harvest_type` | string (enum) | – | document | mapped via reference | yes | `clearcut`, `progressive`, `successive`, `selection`, `conservation`, `hygiene`, `accidental`, `thinning`, `cleaning`, `other` | F |
| `harvest_type_raw` | string | – | document | verbatim | yes | – | M |
| `extraction_distance_m` | float64 | m | APV / tech spec | parsed (*distanța de colectare*) | yes | 0–10 000 | F |
| `extraction_method_planned` | string (enum) | – | tech spec | mapped | yes | `tractor`, `cable`, `animal`, `manual`, `mixed`, `other` | F |
| `transport_distance_km_doc` | float64 | km | tech spec | parsed | yes | 0–500 | F* (only if stated before tender) |
| **Economic values** | | | | | | | |
| `price_basis` | string (enum) | – | document | §3.1 | no | `estimated_tariff`, `awarded_price`, `actual_cost` | M |
| `currency_original` | string | ISO 4217 | document | parsed | no | `RON`, `EUR` | M |
| `vat_status` | string (enum) | – | document | parsed | no | `excl`, `incl`, `unknown` | Q |
| `exploit_cost_ron_m3_nominal` | float64 | RON/m³ (excl. VAT) | document | parsed + normalized | yes | 1–2 000 | T (source) |
| `transport_cost_ron_m3_nominal` | float64 | RON/m³ (excl. VAT) | document | parsed + normalized | yes | 0.5–1 000 | T (source) |
| `cost_components_json` | string (JSON) | RON/m³ | document | per phase (felling, skidding, loading…) when itemized | yes | – | M |
| `contract_value_total_ron` | float64 | RON | document | parsed | yes | > 0 | X |
| `awarded_value_ron` | float64 | RON | award notice | parsed | yes | > 0 | X |
| `n_bids` | int16 | – | award notice | parsed | yes | 0–100 | X |
| `winner_name` | string | – | award notice | parsed | yes | – | X |
| **Deflation** | | | | | | | |
| `price_index_series` | string | – | reference | config | no | series id | M |
| `price_index_value` | float64 | index | `price_index.csv` | lookup by `price_reference_date` year | yes | > 0 | M |
| `deflator_base_year` | int16 | year | config | – | no | – | M |
| `exploit_cost_ron_m3_real` | float64 | RON/m³ (base-year RON) | derived | nominal × index(base) ÷ index(year) | yes | 1–3 000 | **T** |
| `transport_cost_ron_m3_real` | float64 | RON/m³ (base-year RON) | derived | as above | yes | 0.5–1 500 | **T** |
| `min_wage_ron` | float64 | RON/month | `min_wage.csv` | lookup by year | yes | > 0 | F |
| **Quality & provenance** | | | | | | | |
| `extraction_confidence` | float32 | 0–1 | pipeline | min confidence of the fields used | no | 0–1 | Q |
| `source_extract_ids` | list<string> | – | 5.2 | FKs of cells used | no | – | M |
| `source_pages` | list<int32> | – | 5.2 | – | yes | – | M |
| `manual_override` | bool | – | corrections overlay | any field overridden | no | – | Q |
| `qa_flags` | list<string> | – | validators | §7 | no (empty list) | known flags | Q |
| `normalizer_version` | string | – | code | – | no | – | M |

### 5.4 `forest_unit` (GeoParquet, EPSG:3844)

Grain: one management unit polygon of one vintage.

| Column | Type | Unit | Source | Method | Null | Range | Role |
|---|---|---|---|---|---|---|---|
| `ua_uid` | string | – | pipeline | `ds_key\|os_key\|up_num\|ua_key\|an` | no | – | ID |
| `geom_hash` | string | – | pipeline | SHA-256 of normalized WKB | yes (no geometry) | – | ID |
| `objectid` | int64 | – | ArcGIS | copy (list when dissolved) | no | > 0 | ID |
| `directie`, `ocol`, `up`, `ua` | string | – | ArcGIS | verbatim | yes | – | M |
| `ds_key`, `os_key` | string | – | normalizer | §4 rule 1 | no | – | ID |
| `up_num` | int16 | – | normalizer | §4 rule 2 | yes | 1–99 | ID |
| `ua_key` | string | – | normalizer | §4 rule 3 | no | – | ID |
| `an` | int16 | year | ArcGIS | management-plan vintage | yes | 1990–2030 | M |
| `spr_src` | float64 | ha (to verify) | ArcGIS | copy | yes | ≥ 0 | M |
| `shape_area_src`, `shape_length_src` | float64 | native units | ArcGIS | copy | yes | ≥ 0 | M |
| `area_ha` | float64 | ha | derived | area in EPSG:3844 ÷ 10 000 | yes | 0.01–2 000 | F |
| `perimeter_m` | float64 | m | derived | EPSG:3844 | yes | > 0 | F |
| `compactness` | float32 | 0–1 | derived | 4πA/P² (Polsby-Popper) | yes | 0–1 | F |
| `n_parts` | int16 | – | derived | polygon parts | yes | ≥ 1 | Q |
| `centroid_x`, `centroid_y` | float64 | m (EPSG:3844) | derived | centroid | yes | Romania bbox | M |
| `centroid_in_polygon` | bool | – | derived | contains test | yes | – | Q |
| `geom_valid_original` | bool | – | validator | `is_valid` before repair | no | – | Q |
| `geom_repair` | string (enum) | – | validator | `none`, `make_valid`, `dissolved`, `sliver_removed` | no | enum | Q |
| `area_ratio_spr` | float32 | ratio | derived | `area_ha ÷ spr_src` | yes | 0–10 | Q |
| `geometry` | geometry (MultiPolygon) | EPSG:3844 | ArcGIS | §4.6 | yes | valid | M |
| `source_query_hash` | string | – | HTTP cache | FK | no | – | M |
| `fetched_at` | timestamp[UTC] | – | HTTP cache | – | no | – | M |

### 5.5 `obs_ua_link`

| Column | Type | Unit | Source | Method | Null | Range | Role |
|---|---|---|---|---|---|---|---|
| `obs_id` | string | – | 5.3 | FK | no | – | ID |
| `ua_ref_raw` | string | – | document | verbatim reference | no | – | M |
| `ua_uid` | string | – | 5.4 | FK, null if not matched | yes | – | ID |
| `match_status` | string (enum) | – | matcher | `exact`, `alias`, `ua_relaxed`, `fuzzy_accepted`, `fuzzy_review`, `ambiguous`, `manual`, `match_suspect`, `not_found` | no | enum | Q |
| `match_reason` | string | – | matcher | sub-reason / rule id | yes | – | Q |
| `match_score` | float32 | 0–1 | matcher | similarity | yes | 0–1 | Q |
| `n_candidates` | int16 | – | matcher | – | no | ≥ 0 | Q |
| `vintage_gap_years` | int16 | years | derived | `harvest_year − an` | yes | −10…+40 | Q |
| `ua_area_in_apv_ha` | float64 | ha | APV | area of the APV inside this UA, if stated | yes | 0–2 000 | F |
| `weight_area_ha` | float64 | ha | derived | `ua_area_in_apv_ha`, else `area_ha` | yes | > 0 | M |
| `weight_source` | string (enum) | – | derived | `apv_area`, `geometry_area`, `equal` | no | enum | Q |
| `weight_norm` | float64 | 0–1 | derived | weight ÷ Σ weights over matched UAs of the obs | yes | 0–1 | M |

### 5.6 `ua_terrain` (feature store, one row per `geom_hash` × `dem_version` × `terrain_version`)

All elevations in metres above EGM2008; slopes in degrees; derived from DSM.

| Column | Type | Unit | Calculation | Null | Range | Role |
|---|---|---|---|---|---|---|
| `geom_hash`, `dem_version`, `terrain_version` | string | – | keys | no | – | ID |
| `elev_min`, `elev_max`, `elev_mean`, `elev_median` | float32 | m | coverage-weighted zonal stats on `dem_3844` | yes | −10…2 600 | F |
| `elev_std` | float32 | m | weighted std | yes | 0–800 | F |
| `elev_range` | float32 | m | max − min | yes | 0–2 000 | F |
| `slope_mean`, `slope_median`, `slope_max` | float32 | ° | zonal stats on `slope_deg` | yes | 0–90 | F |
| `slope_std` | float32 | ° | weighted std | yes | 0–45 | F |
| `slope_p90` | float32 | ° | weighted 90th percentile | yes | 0–90 | F |
| `slope_pct_gt_10/20/30/35` | float32 | % of valid area | Σ coverage where slope > t ÷ Σ coverage (thresholds configurable) | yes | 0–100 | F |
| `slope_mean_smooth` | float32 | ° | on `slope_deg_smooth` | yes | 0–90 | F |
| `slope_mean_interior` | float32 | ° | on UA eroded 30 m | yes | 0–90 | F |
| `tri_mean`, `tri_p90` | float32 | m | zonal on `tri` | yes | 0–500 | F |
| `tpi_mean_r300`, `tpi_std_r300` | float32 | m | zonal on `tpi_r300` | yes | −300…300 | F |
| `northness_mean`, `eastness_mean` | float32 | −1…1 | mean of cos/sin aspect over non-flat cells | yes | −1…1 | F |
| `aspect_circ_mean_deg` | float32 | ° (0 = N) | atan2(mean sin, mean cos) | yes | 0–360 | F |
| `aspect_concentration` | float32 | 0–1 | mean resultant length | yes | 0–1 | F |
| `flat_fraction` | float32 | 0–1 | share of cells with slope < 1° | yes | 0–1 | F |
| `relief_r1000_mean` | float32 | m | zonal on `relief_r1000` | yes | 0–2 000 | F |
| `hypsometric_integral` | float32 | 0–1 | (mean − min) ÷ (max − min) | yes | 0–1 | F |
| `valid_cell_coverage` | float32 | cells | Σ coverage of valid cells | no | ≥ 0 | Q |
| `nodata_fraction` | float32 | 0–1 | NoData coverage ÷ total | no | 0–1 | Q |
| `edge_cell_fraction` | float32 | 0–1 | share of UA within 30 m of its boundary | no | 0–1 | Q |
| `dem_surface_type` | string | – | constant `DSM` | no | `DSM`, `DTM` | M |
| `dem_tiles` | list<string> | – | tiles intersecting UA | no | – | M |
| `computed_at` | timestamp[UTC] | – | clock | no | – | M |

### 5.7 `ua_access` (feature store, one row per `geom_hash` × `osm_snapshot` × `access_version`)

Prefix `osm_` = derived from OSM-mapped roads only.

| Column | Type | Unit | Calculation | Null | Range | Role |
|---|---|---|---|---|---|---|
| `geom_hash`, `osm_snapshot`, `access_version` | string | – | keys | no | – | ID |
| `osm_dist_bnd_any_m` | float32 | m | boundary → nearest vehicle road | yes | 0–50 000 | F |
| `osm_dist_ctr_any_m` | float32 | m | centroid → nearest vehicle road | yes | 0–50 000 | F |
| `osm_dist_bnd_forest_m` | float32 | m | boundary → nearest forest road | yes | 0–50 000 | F |
| `osm_dist_bnd_public_m` | float32 | m | boundary → nearest public road | yes | 0–50 000 | F |
| `osm_dist_bnd_paved_m` | float32 | m | boundary → nearest paved road (known paved only) | yes | 0–100 000 | F |
| `osm_len_in_ua_m` | float32 | m | Σ road length inside UA (all classes) | yes | ≥ 0 | F |
| `osm_len_in_ua_forest_m` | float32 | m | forest roads inside UA | yes | ≥ 0 | F |
| `osm_density_in_ua_m_ha` | float32 | m/ha | length ÷ area | yes | 0–500 | F |
| `osm_density_b500/b1000/b2000_m_ha` | float32 | m/ha | ring around boundary | yes | 0–500 | F |
| `osm_forest_density_b1000_m_ha` | float32 | m/ha | forest roads only | yes | 0–500 | F |
| `osm_best_tracktype_b500` | int8 | grade 1–5 | best (lowest) grade within 500 m | yes | 1–5 | F |
| `osm_restricted_share_b1000` | float32 | 0–1 | restricted length ÷ total | yes | 0–1 | F |
| `osm_snap_dist_m` | float32 | m | UA → snapped graph node | yes | ≥ 0 | Q |
| `osm_netdist_public_m` | float32 | m | Dijkstra snapped node → public road | yes | 0–200 000 | F |
| `osm_netdist_paved_m` | float32 | m | → known paved road | yes | 0–200 000 | F |
| `osm_netdist_primary_m` | float32 | m | → trunk/primary/secondary | yes | 0–300 000 | F |
| `osm_detour_index_public` | float32 | ratio | network ÷ straight-line | yes | 1–20 | F |
| `osm_connected_to_public` | bool | – | component test | yes | – | F |
| `osm_component_size_km` | float32 | km | length of nearest road's component | yes | ≥ 0 | F |
| `osm_intersection_density_b1000` | float32 | 1/km² | nodes degree ≥ 3 | yes | ≥ 0 | F |
| `osm_dead_end_ratio_b1000` | float32 | 0–1 | degree-1 nodes ÷ all nodes | yes | 0–1 | F |
| `osm_completeness_ratio` | float32 | ratio | 5 km forest-road density ÷ DS median | yes | 0–50 | Q |
| `route_truncated` | bool | – | route hit graph boundary | no | – | Q |
| `computed_at` | timestamp[UTC] | – | clock | no | – | M |

### 5.8 `observation_features` and training tables

`observation_features` has one row per `obs_id` with the aggregated columns of 5.4, 5.6 and 5.7 prefixed `agg_` (e.g. `agg_slope_mean`, `agg_osm_dist_bnd_forest_m`) plus:

| Column | Type | Unit | Calculation | Null | Range | Role |
|---|---|---|---|---|---|---|
| `n_ua_refs` | int16 | – | count of references | no | ≥ 0 | Q |
| `n_ua_matched` | int16 | – | references with accepted status | no | ≥ 0 | Q |
| `matched_area_ha` | float64 | ha | Σ `weight_area_ha` over matched | yes | ≥ 0 | F |
| `matched_area_fraction` | float32 | 0–1 | matched ÷ (matched + estimated unmatched) | yes | 0–1 | Q |
| `match_status_overall` | string (enum) | – | worst accepted status among links, `not_found` if none | no | enum | Q |
| `max_vintage_gap_years` | int16 | years | max over links | yes | – | Q |
| `aggregation_version` | string | – | code | no | – | M |

`train_exploitation` / `train_transport` = `economic_observation` (role `F`, `T`, `Q` columns, ID columns) ⨝ `observation_features`, plus:

| Column | Type | Calculation | Role |
|---|---|---|---|
| `target` | float64 | `exploit_cost_ron_m3_real` resp. `transport_cost_ron_m3_real` | T |
| `target_nominal` | float64 | nominal counterpart | M |
| `train_eligible` | bool | no `exclude`-severity flag for this task (§7.3) | Q |
| `qa_severity` | string (enum) | `ok`, `warn`, `exclude` | Q |
| `group_os` | string | `os_key` (split group) | ID |
| `split` | string (enum) | `train`, `test` (+ `cv_fold` int8) | M |
| `sample_weight_dedup` | float32 | 1 ÷ number of rows of the same `apv_key` and `price_basis` | M |
| `dataset_version` | string | export id | M |

---

## 6. Multi-parcel aggregation

One observation may reference several UAs, and one UA may appear in several observations. The link table carries the weight `w_i = weight_norm` (APV area inside the UA if stated, else UA area). Only links with accepted status (`exact`, `alias`, `ua_relaxed`, `fuzzy_accepted`, `manual`) contribute.

| Feature kind | Aggregation `[R-AGG-*]` |
|---|---|
| Means (elevation, slope, TRI, TPI, densities in rings, northness/eastness) | Area-weighted mean Σ wᵢ·xᵢ, renormalized over UAs where xᵢ is not null. |
| Minimum / maximum | Min / max over UAs. |
| Median, percentiles (`slope_p90`, `elev_median`) | **Recomputed** from the pixels of the union polygon (exact). Weighted average of per-UA medians is not used. Union stats are computed in stage 11 for multi-UA observations only. |
| Standard deviation | Recomputed on the union (pooled variance from per-UA count, mean, std is the cheaper exact alternative). |
| Shares (`slope_pct_gt_*`, `flat_fraction`, `nodata_fraction`) | Area-weighted mean (exact for shares). |
| Aspect | Weighted mean of sin and cos components, then atan2; concentration from the pooled resultant. |
| Straight-line distances | `min` (best access) **and** area-weighted mean (typical access) as two columns. |
| Network distances | `min` and area-weighted mean. |
| Lengths inside parcel | Sum; density = Σ length ÷ Σ area. |
| Booleans (`osm_connected_to_public`) | Area share of UAs where true. |
| Area | Sum of matched weights. |
| Coverage rule | If matched UAs carry < 50 % of the estimated observation area, aggregated features are still computed but `partial_match` is `exclude`-severity. |

The same UA referenced by several observations is computed once in the feature store; observations sharing a UA are kept in the same split group (they share `os_key` by construction).

---

## 7. Data quality and validation

### 7.1 Matching statuses and flags

Each flag has a **severity** that may differ per task (`E` = exploitation, `Tr` = transport). Severity `exclude` makes `train_eligible=false` for that task; nothing is deleted `[R-QA-1]`.

### 7.2 Validation rules

| ID | Area | Rule | Flag | Severity |
|---|---|---|---|---|
| VR-01 | Missing | Target null for the task | `no_target` | exclude |
| VR-02 | Missing | Volume null (needed to interpret RON/m³ sanity) | `no_volume` | warn |
| VR-03 | Missing | Any required ID (`doc_id`, `os_key`) null | `missing_key` | exclude |
| VR-04 | Duplicates | Same `doc_id`, lot, APV, price basis twice | `dup_exact` → second row dropped from **training table only** | exclude |
| VR-05 | Duplicates | Same `apv_key` and price basis in several documents (re-tender) | `dup_retender`; `sample_weight_dedup` applied | warn |
| VR-06 | Duplicates | Same values but different APV ids within a procedure (copy-paste in docs) | `dup_suspect_values` | warn |
| VR-07 | Geometry | Invalid geometry repaired with area change > 1 % | `geom_repaired_major` | warn |
| VR-08 | Geometry | Geometry empty / non-repairable | `geom_invalid` | exclude |
| VR-09 | Matching | `match_status ∈ {fuzzy_review, ambiguous, not_found, match_suspect}` for all links | `unmatched` | exclude |
| VR-10 | Matching | Matched area < 50 % | `partial_match` | exclude |
| VR-11 | Area | APV area > 1.1 × matched UA area | `area_apv_gt_ua` | exclude (likely wrong match) |
| VR-12 | Area | `area_ratio_spr` outside 0.9–1.1 | `area_spr_mismatch` | warn |
| VR-13 | Area | Recomputed area differs from `SHAPE__Area` by a factor consistent with a wrong CRS assumption | `crs_suspect` | warn (blocks stage if > 5 % of rows) |
| VR-14 | CRS | Any layer not in its declared CRS; coordinates outside Romania bbox (EPSG:3844 x 100 000–900 000, y 200 000–800 000) | `crs_invalid` | **blocking** |
| VR-15 | CRS | DEM grid not aligned to the configured origin/resolution | – | **blocking** |
| VR-16 | Boundaries | `vintage_gap_years > 10` (plan revised since harvest) | `vintage_gap` | warn; > 20 → exclude |
| VR-17 | Boundaries | Harvest year before `an` (polygon from a later plan) | `geometry_newer_than_harvest` | warn |
| VR-18 | Economics | Target outside hard range (§5.3) | `value_out_of_range` | exclude |
| VR-19 | Economics | Target outside soft range (initial: exploitation 30–400 RON/m³, transport 5–200 RON/m³ real; recalibrated after the first 100 observations) | `value_unusual` | warn |
| VR-20 | Economics | Robust z-score (median/MAD within harvest type × year) > 4 | `value_outlier` | warn |
| VR-21 | Economics | `contract_value_total ≠ tariff × volume` by > 5 % when both known | `value_inconsistent` | warn |
| VR-22 | Economics | `vat_status=unknown` | `vat_unknown` | warn |
| VR-23 | Economics | Transport and exploitation costs identical | `cost_columns_confused` | exclude |
| VR-24 | Raster | `nodata_fraction > 0.2` / `> 0.5` / `= 1` | `dem_partial` / `dem_insufficient` / `dem_no_coverage` | warn / exclude / exclude |
| VR-25 | Roads | `osm_completeness_ratio < 0.25` | `osm_sparse_area` | warn |
| VR-26 | Roads | `route_truncated` or `no_network_path` | same | warn |
| VR-27 | Units | Value suggests wrong unit (e.g. area > 1 000 "ha" likely m²; extraction distance < 5 "m" likely km) | `unit_suspect` | exclude until reviewed |
| VR-28 | Units | Any feature column with unit not in schema metadata | – | **blocking** |
| VR-29 | Inflation | Price index missing for the year | `no_deflator` → real target null | exclude |
| VR-30 | Inflation | Year of price reference inferred | `price_date_inferred` | warn |
| VR-31 | Leakage | Any `X` column or other-task target present in a training table's feature list | – | **blocking** |
| VR-32 | Leakage | A feature with absolute Spearman correlation > 0.95 to the target | `leakage_suspect` report entry | warn (manual review) |
| VR-33 | Leakage | A `group_os` value present in both train and test | – | **blocking** |
| VR-34 | Zero-substitution | Any feature column where nulls in an upstream table became 0 downstream (checked by joining back) | – | **blocking** `[R-QA-2]` |
| VR-35 | Schema | Column set, types, nullability, hard ranges match the schema | – | **blocking** |

### 7.3 Training eligibility

`train_eligible` = (no `exclude` flag for the task) AND (`match_status_overall` accepted) AND (`extraction_confidence ≥ 0.7` or `manual_override`). The export always contains all rows so exclusion rules can be changed and re-applied without rerunning upstream stages.

### 7.4 Inflation and comparability

- Nominal values are kept. Real targets use the INS CPI annual average (base year configurable, default the last full year) `[R-INF-1]`.
- The deflator series is a reference file with retrieval date; switching series creates a new dataset version.
- `harvest_year` and `min_wage_ron` stay as features so models can learn residual time effects (labour cost jumps are poorly captured by CPI).
- Real values for years whose index is still provisional are flagged `index_provisional`.

---

## 8. Error handling and retries

| Category | Policy |
|---|---|
| HTTP transient (timeouts, connection reset, 429, 500, 502, 503, 504) | Retry up to 6 times, exponential backoff with full jitter (base 2 s, cap 120 s); honour `Retry-After`. |
| ArcGIS logical errors | ArcGIS often answers **HTTP 200 with `{"error": {...}}`**. The client parses every body; error codes 400/498/499 are not retried, 500/503 inside the body are retried. |
| Pagination integrity | Sum of page sizes must equal the count query; duplicate `objectid` across pages → re-fetch the district from offset 0 once, then mark `fetch_failed`. |
| Rate limiting | Global token bucket (default 2 requests/s to gis.mmap.ro, configurable); identify with a generic User-Agent string. |
| Circuit breaker | 10 consecutive failures to one host → stop the stage, keep checkpoints, exit non-zero with a resumable state. |
| Downloads (DEM, PBF) | Resumable `.part` files with `Range` requests; verify checksum (ETag/MD5) and that the file opens; one re-download on mismatch. |
| Record-level errors | Quarantined with error code, never abort the batch; the run summary lists counts per code. |
| Systemic errors | Config invalid, schema mismatch, CRS violations, disk full → fail fast before writing outputs. |
| Concurrency | One lock file per stage output directory; a second concurrent run of the same stage exits. |
| Logging | Structured JSON lines (`70_logs/<run_id>/<stage>.jsonl`): timestamp, stage, entity id, event, error code, duration. |

---

## 9. Storage, caching and reproducibility

### 9.1 Format evaluation

| Format | Strengths | Weaknesses | Decision |
|---|---|---|---|
| CSV | Universal, diff-able, editable by reviewers | No types, no geometry, encoding/decimal issues, slow | **Only** for human-edited files: aliases, corrections, manual matches, review sheets (UTF-8, `.` decimal). |
| Parquet | Typed, columnar, compressed, fast with DuckDB/Polars/Pandas, deterministic writes | Not editable by hand | **Default** for all tabular data. |
| GeoParquet | Parquet + geometry + CRS metadata, fast, works with GeoPandas and DuckDB spatial, already used in ForestGuard | Some GIS desktop tools need recent versions | **Default** for geometries (`forest_unit`, `roads`). |
| GeoPackage | Single-file SQLite, good QGIS support, spatial index | Slower for analytics, file locking, larger | **Export only** for manual inspection in QGIS (`exports/*.gpkg`). |
| PostgreSQL/PostGIS | Concurrent access, mature spatial SQL, good at nationwide scale | Server to run and maintain, harder reproducibility of snapshots | **Not in MVP.** Revisit if multiple users edit concurrently or the feature store exceeds what DuckDB handles comfortably. The schema is designed to load into PostGIS unchanged. |
| COG GeoTIFF | Tiled, overviews, windowed reads | – | All rasters. VRT for mosaics. |

DuckDB (already a ForestGuard dependency) is the query engine over Parquet/GeoParquet; it does not own the data.

### 9.2 Directory structure

```
backend/
  costdata.toml                         # all thresholds, paths, versions (snapshotted per run)
  src/forestguard/costdata/
    __init__.py
    cli.py                              # `forestguard costdata <stage>|run|status|report`
    config.py                           # Pydantic settings from costdata.toml
    runner.py                           # stage contract, manifests, locks, checkpoints
    manifest.py
    schemas/                            # Pydantic records + pyarrow schemas (single source of truth)
      economic.py  forest_unit.py  features.py  training.py
    normalize/
      text.py  numerals.py  units.py  species.py  harvest_type.py
    io/
      http.py                           # retry, rate limit, response cache
      arcgis.py  dem_tiles.py  osm.py  documents.py
    stages/
      s01_ingest.py  s02_raw.py  s03_normalize.py  s04_match.py  s05_arcgis.py
      s06_geometry.py  s07_dem.py  s08_terrain.py  s09_osm.py  s10_access.py
      s11_integrate.py  s12_validate.py  s13_export.py
    validate/
      rules.py                          # VR-xx, one function each
      report.py
  tests/costdata/
    fixtures/                           # recorded ArcGIS pages, tiny DEMs, tiny PBF, sample docs
    test_normalize_*.py  test_match.py  test_terrain.py  test_access.py  test_aggregate.py ...

data/costdata/                          # configurable root, git-ignored except 00_reference
  00_reference/                         # aliases, species, harvest types, price index, min wage (in git)
  10_raw/
    seap/inbox/                         # drop zone
    seap/docs/<sha256>.<ext>            # immutable originals
    seap/opendata/<dataset>_<date>.csv
    arcgis/<query_hash>.geojson.gz
    arcgis/index.parquet
    dem/glo30/<tile>.tif
    osm/romania-YYMMDD.osm.pbf (+ .md5)
  20_extracted/
    economic_extraction_raw.parquet
    review/<doc_id>.csv
    manual_corrections.csv  manual_matches.csv
  30_interim/
    source_document.parquet  economic_observation.parquet  economic_observation_ua_refs.parquet
    forest_unit.parquet  obs_ua_link.parquet  geometry_issues.parquet
    _quarantine/<stage>.parquet
  40_derived/
    dem/<dem_version>/dem.vrt  dem_3844.tif  slope_deg.tif  aspect_deg.tif  tri.tif
                      tpi_r300.tif  relief_r1000.tif  slope_deg_smooth.tif
    osm/<snapshot>/roads.parquet  graph_nodes.parquet  graph_edges.parquet
  50_features/
    ua_terrain/dem=<v>/terrain=<v>/part-*.parquet
    ua_access/osm=<v>/access=<v>/part-*.parquet
    observation_features/<agg_version>.parquet
  60_datasets/<cd-YYYYMMDD-hash>/
    train_exploitation.parquet  train_transport.parquet  observations_all.parquet
    forest_unit_features.parquet  schema.json  manifest.json  DATACARD.md  validation_report.json
  70_logs/<run_id>/<stage>.jsonl  run_manifest.json
  80_reports/<run_id>/validation_report.html
  exports/*.gpkg                        # QGIS inspection only
```

### 9.3 Caching

| Cache | Key | Invalidation |
|---|---|---|
| HTTP responses | SHA-256 of method + URL + sorted normalized params | Never automatic; `--refresh-arcgis` creates new entries, old ones kept. |
| DEM tiles | Tile id + ETag | Manual (new `dem_version`). |
| Derived rasters | `dem_version` + derivative parameters hash | Parameter change → new directory. |
| OSM layers / graph | PBF SHA-256 + classification rules hash | New snapshot or rule change → new directory. |
| UA features | `geom_hash` + input version + feature code version | Only rows with missing keys are computed. |
| Observation features | Hash of linked (`ua_uid`, weights) + feature versions | Recomputed for affected observations only. |

### 9.4 Incremental processing, checkpointing, idempotence

- **New documents:** stages 1–4 process only new `doc_id`s; stage 5 fetches only districts not in the cache; stages 8/10 compute only new `geom_hash` keys; stages 11–13 rebuild the (small) observation tables.
- **Checkpoints:** each batch writes a `part-<batch>.parquet` plus an entry in the stage manifest; resume skips finished batches.
- **Idempotence:** re-running a stage with unchanged inputs is a no-op; output files are written deterministically (sorted by key, fixed compression and row-group size, no timestamps inside data except `computed_at`, which is excluded from content hashes).
- **Nationwide scale:** UA features run per district partitions with a process pool; rasters are read windowed; no step needs the whole layer in memory.

### 9.5 Versioning and traceability

- Every derived row can be traced: training row → `obs_id` → `source_extract_ids` → `doc_id` + page + bbox; and → `ua_uid` → `source_query_hash` → cached response; and → feature store keys → `dem_version` / `osm_snapshot`.
- Datasets are immutable directories with a manifest; the `DATACARD.md` lists sources, licences (OSM ODbL attribution, Copernicus DEM licence), coverage, exclusions and known biases.
- Git holds code, config and `00_reference`. Large data is not versioned in git; DVC can be added later if datasets must be shared, but is not an MVP dependency.

---

## 10. Technology stack

Python 3.12, managed with **uv** like the rest of the backend.

| Library | Role | Assessment |
|---|---|---|
| **Pandas** | Tabular processing, required by GeoPandas | Use for geo-adjacent tables. |
| **Polars** | Fast tabular processing | Optional; DuckDB already covers heavy joins/aggregations. Not in MVP. |
| **DuckDB (+ spatial)** | SQL over Parquet, integration stage | Already a dependency; use for stage 11 and reports. |
| **GeoPandas** | Vector I/O and operations, GeoParquet read/write | Use. |
| **Shapely 2** | Geometry validation (`make_valid`), STRtree, vectorized distances | Already a dependency. |
| **PyProj** | CRS definitions, pinned transformations | Use; store transformation pipeline string in manifests. |
| **Rasterio** | Raster I/O, windowed reads, warping | Use. |
| **GDAL** | VRT building, warping, OSM PBF driver, COG creation | Comes with Rasterio wheels for most operations; CLI tools (`gdalbuildvrt`, `gdalwarp`) optional. On Windows, prefer wheels or conda-forge over system GDAL. |
| **NumPy / SciPy** | Derivative kernels (slope, TRI, TPI annulus via convolution), sparse Dijkstra | Use; `scipy.sparse.csgraph` gives fast shortest paths without a graph DB. |
| **exactextract** | Coverage-weighted zonal statistics | Recommended over rasterstats for small polygons. |
| **Rasterstats** | Zonal statistics | Fallback only (pixel-centre/all-touched bias on small UAs). |
| **Pyrosm** | Read PBF into GeoDataFrames | Convenient but maintenance is slow and nationwide reads are memory-hungry; evaluate on the Romania extract in M0. Fallback: osmium-tool `tags-filter` + GDAL OSM driver. |
| **OSMnx** | Graph building and analysis | Primarily Overpass-oriented; useful for prototyping on small areas, not for nationwide PBF processing. Not in MVP. |
| **Requests** | HTTP client with urllib3 `Retry` | Use, no extra retry library needed. |
| **Pydantic 2** | Record validation, config | Already a dependency. |
| **PyArrow** | Parquet schemas, deterministic writing | Already a dependency. |
| **pdfplumber, OCRmyPDF/Tesseract (`ron`)** | Document extraction | Use for stage 1; Tesseract is a system dependency, only needed for scanned PDFs. |
| **openpyxl, python-docx** | XLSX/DOCX parsing | Use. |

Excluded from MVP: PostGIS, Airflow/Prefect/Dagster (the stage runner is ~200 lines), Spark/Dask, cloud APIs for terrain, routing engines (OSRM/Valhalla) — the latter can replace the SciPy routing if true haul routing to known destinations becomes a requirement.

---

## 11. ML readiness

### 11.1 Prediction tasks

| Task | Target | Table |
|---|---|---|
| Exploitation cost | `exploit_cost_ron_m3_real`, `price_basis = estimated_tariff` (MVP) | `train_exploitation` |
| Transport cost | `transport_cost_ron_m3_real`, same basis | `train_transport` |

Awarded prices, if enough are collected, form separate tables (`*_awarded`) and are never pooled with estimated tariffs.

### 11.2 Feature availability at inference time

Inference scenario: a forestry district prepares a new tender; the APV and the parcel are known, the tender has not happened.

| Feature group | Available at inference | Notes |
|---|---|---|
| Parcel identity → geometry, area, shape | Yes | |
| Terrain (all `ua_terrain` features) | Yes | |
| OSM access (all `ua_access` features) | Yes (current snapshot) | For historical training rows the snapshot is newer than the harvest (§11.3). |
| APV data: volume, area, species shares, mean tree volume, harvest type, extraction distance | Yes | The APV is drawn up before the tender. |
| Planned extraction method, documented transport distance | Yes, if in the tender documents | |
| `harvest_year`, `min_wage_ron` | Yes | |
| DS (directorate) as a categorical | Yes | Allowed; OS is the grouping key and is **not** a feature (it would not generalize to unseen districts under grouped splits). |
| Contract total, awarded value, bids, winner | **No** | Role `X`. |
| The other task's target | **No** by default | Both are set in the same document; using one to predict the other is only allowed in an explicitly named experiment. |
| Post-harvest measurements (actual volume, reception records) | **No** | Not collected as features. |

### 11.3 Leakage prevention

1. Role `X` columns are physically absent from `train_*.parquet` (they stay in `observations_all.parquet`) — VR-31 blocks export otherwise.
2. `contract_value_total_ron` = tariff × volume; even ratios derived from it are blocked.
3. Re-tenders of the same APV share a group and get dedup weights (VR-05).
4. Temporal mismatch of OSM (roads built for the harvest itself) is a known mild leakage; quantify it by comparing features from an older Geofabrik snapshot for a sample (M6) and document it in the data card.
5. DEM acquisition (2011–2015) precedes or overlaps many harvests; cleared stands appear lower in the DSM. `dem_surface_type` and acquisition period are recorded; the effect is reported, not corrected.
6. Statistics used for scaling/encoding must be fitted inside training folds (ML-stage rule, recorded here so the dataset does not pre-compute global encodings).

### 11.4 Grouped splits

- **Group:** `os_key` (forestry district). All observations of one district are in one partition `[R-SPLIT-1]`.
- **Test set:** ≈ 20 % of districts, assigned by a stable hash of `os_key` (`hash mod 100 < 20`) so adding new districts never moves existing ones. Balance is checked per DS region and target quartile; if unbalanced, the salt in config is changed (recorded in the manifest).
- **Cross-validation:** 5-fold `GroupKFold` on the remaining districts, folds also by stable hash; `cv_fold` stored.
- **Optional stricter checks** (reported, not default): leave-one-DS-out; spatial buffer excluding training UAs within 5 km of any test UA; temporal hold-out of the latest harvest year.
- VR-33 enforces no group overlap.

---

## 12. Testing strategy

| Level | What | How |
|---|---|---|
| Unit – normalizers | Diacritics (cedilla vs comma), prefixes, whitespace, Roman numerals incl. OCR confusions, UA codes, Romanian number formats, unit conversion, species parsing | Table-driven pytest cases; property tests (Hypothesis, dev-only) for round-trips such as numeral conversion. |
| Unit – matching | Each cascade step, duplicates, vintages, ambiguous cases | Small synthetic `forest_unit` table. |
| Unit – geometry | Self-intersections, bow-ties, slivers, multipart, wrong axis order | Hand-made WKT fixtures. |
| Unit – terrain | Slope, aspect, TRI, TPI correctness | Synthetic DEMs: inclined plane (known slope ± 0.1°, known aspect), cone, flat; edge-artifact test: stats on a parcel at a window boundary equal stats computed on the full raster. |
| Unit – zonal stats | Coverage weighting, NoData handling, small polygons | 5 × 5 rasters with known values; polygon smaller than a cell. |
| Unit – access | Distances, densities, network distances, truncated routes | Tiny synthetic road network (GeoParquet) with known answers; one tiny real PBF clip. |
| Unit – aggregation | Weighted means, union percentiles, min/max, null renormalization | Two- and three-UA synthetic observations. |
| Contract – ArcGIS | Pagination, `exceededTransferLimit`, HTTP-200 errors, count mismatch | Recorded responses replayed with a fake transport; no network in CI. |
| Integration | Full pipeline on one district with 10 sample documents | Fixtures under `tests/costdata/fixtures/`; asserts row counts, statuses, no blocking validation failures. |
| Idempotence/resume | Second run is a no-op; killed run resumes | Run twice and compare manifests/hashes; simulate crash after a batch. |
| Regression | Dataset hash stable for unchanged inputs | Golden manifest for the integration fixture. |
| Validation rules | Each VR-xx triggers on a crafted bad row and not on a good one | Parametrized tests. |
| Live smoke (manual, not CI) | Real ArcGIS service reachable, schema unchanged | `forestguard costdata check-sources`. |

---

## 13. MVP roadmap

| Milestone | Content | Exit criterion |
|---|---|---|
| **M0 – Foundations** (week 1) | Package skeleton, config, stage runner with manifests/checkpoints, schemas, HTTP client + cache; answer open questions §15.3 (ArcGIS `maxRecordCount`, `spr` meaning, native CRS, vintages); Pyrosm vs GDAL OSM spike. | `forestguard costdata status` runs; open questions documented. |
| **M1 – Economic data** (weeks 2–3) | Stages 1–3 for 50 documents from 2–3 directorates; review sheets; normalizers with tests. | ≥ 50 observations with targets, field-level provenance. |
| **M2 – Parcels** (weeks 3–4) | Stages 5, 6, 4 for those districts; review workflow for ambiguous matches. | ≥ 80 % of references `exact`/`alias`/`manual`. |
| **M3 – Terrain** (weeks 4–5) | Stages 7–8 for the AOI; synthetic-DEM tests. | Terrain features for all matched UAs, tests green. |
| **M4 – Access** (weeks 5–6) | Stages 9–10 for the AOI; routing on regional graph. | Access features for all matched UAs. |
| **M5 – Integration & export** (week 7) | Stages 11–13, validation report, data card, splits. | First dataset version with 200+ observations. |
| **M6 – Scale & hardening** (weeks 8–10) | Extend to 500 observations, full-layer ArcGIS download, nationwide DEM mosaic, per-district parallelism, OSM temporal-mismatch study. | Nationwide UA feature run finishes on one workstation; incremental rerun with 10 new documents touches only new entities. |

---

## 14. Acceptance criteria

| ID | Criterion |
|---|---|
| AC-01 | All 13 stages run from the CLI, individually and as `run`, with manifests and structured logs. |
| AC-02 | A second run with unchanged inputs performs no recomputation and produces a byte-identical dataset with the same version id. |
| AC-03 | A run interrupted during stage 8 resumes and completes without recomputing finished batches. |
| AC-04 | Adding new documents for already-cached districts fetches no ArcGIS data and computes features only for new `geom_hash` values. |
| AC-05 | Every training row can be traced to a document page and to a cached ArcGIS response by following IDs. |
| AC-06 | Every cost value has an explicit `price_basis`; estimated and awarded values never share a target column. |
| AC-07 | No feature column contains a zero that is null upstream (VR-34 passes); network and straight-line distances are separate columns. |
| AC-08 | All geometries in `forest_unit` are valid, MultiPolygon, EPSG:3844; areas are recomputed, source areas only compared. |
| AC-09 | Terrain derivatives on synthetic DEMs are within 0.1° (slope) and 1° (aspect) of analytical values; window-edge test passes. |
| AC-10 | ≥ 80 % of MVP observations are `train_eligible` for at least one task, or the validation report explains the gap by reason. |
| AC-11 | Training tables contain no `X` columns, no other-task target, and no district in both train and test (VR-31, VR-33). |
| AC-12 | The validation report lists counts per flag, per match status and per DS, and the data card lists sources, licences, versions and known biases. |
| AC-13 | Unit and integration tests run offline in CI in under 5 minutes. |

---

## 15. Limitations, assumptions and open questions

### 15.1 Limitations

- **Targets are estimates.** Estimated tariffs reflect the authority's costing method (often norm-based), not market or operational reality; models learn the costing practice. Awarded prices are scarcer and influenced by competition.
- **DSM, not DTM.** Elevation and roughness include canopy effects; slope at stand edges is unreliable.
- **OSM incompleteness and recency.** Forest roads are under-mapped in many areas; the snapshot postdates historical harvests. Network distances measure access to the public network, not the real haul route to an unknown destination.
- **Boundary drift.** The 2026 UA layer may not reflect the management plan in force at harvest time; renumbered UAs may match the wrong polygon or not at all.
- **APV ≠ UA.** Many harvests cover part of a UA (accidental, hygiene, progressive cuts); UA-level terrain describes the surroundings of the harvest rather than the exact cut area.
- **Small sample.** 200–500 observations, clustered in a few districts; grouped evaluation will be noisy.
- **Manual effort.** Scanned documents and ambiguous matches need human review; this is part of the design, not a failure.

### 15.2 Assumptions

- SEAP documents are obtained in compliance with the platform's terms of use; the pipeline ingests files, it does not include a crawler.
- The ArcGIS service stays publicly accessible without authentication and supports pagination and GeoJSON as described.
- The Copernicus DEM GLO-30 COGs on AWS remain publicly accessible; the licence allows this use with attribution.
- Geofabrik dated extracts are retrievable; OSM data is used under ODbL with attribution.
- INS price indices are downloaded manually into `price_index.csv`.
- A single workstation (16–32 GB RAM, ~100 GB free disk) is sufficient for nationwide processing with windowed/partitioned execution.

### 15.3 Open questions to resolve in M0

1. What is `spr` exactly (area in ha? stand area vs total UA area)?
2. What is the layer's native spatial reference, and in which units are `SHAPE__Area` / `SHAPE__Length`?
3. What is `maxRecordCount`, and is there a rate limit?
4. Does the service expose earlier vintages (other layers, or `an` values back to 2017) usable for historical boundary matching?
5. Does `an` denote the management-plan year or the last update?
6. Which directorates publish itemized exploitation phases (felling/skidding/loading) separately from transport, and how consistently?
7. Is a bare-earth DTM (e.g. national LiDAR) obtainable for a pilot area, to quantify DSM bias?

---

## 16. Implementation notes (MVP, 2026-11-28)

Code: `backend/src/forestguard/costdata`, CLI `forestguard costdata ingest|observations|parcels|terrain|build|run|status`.

| Spec | Implemented as |
|---|---|
| Stage 1-2 | The OCR extraction runs upstream; its CSVs (`data/CSV/seap_*.csv`) are the input. `ingest` keeps every value verbatim (`<col>_raw`), parses numbers with OCR repair (`B→8`, `g→9`, `ô→6`, `S→5`, …) and records `parse_flags` per cell. |
| Stage 3 | `observations`: one row per lot (SUMAL APV code). Exploitation target = deviz `TOTAL IV` minus transport lines ÷ net volume (fișa: total min. value ÷ VMT). `VMT − APV price` kept as cross-check (`value_inconsistent` > 15 %). Harvest year from the APV code prefix. |
| Stages 4-6 | `parcels`: districts resolved against the layer's district list; whole districts cached under `10_raw/arcgis`; UA polygons sharing (UP, UA, `an`) dissolved; reprojection with GDAL via rasterio. Manual overlay: `data/CSV/manual/parcel_locations.csv`. |
| Stages 7-8 | `terrain`: GLO-30 COG tiles downloaded on demand; per observation geometry (union of its UAs) a 30 m EPSG:3844 window with 1 km halo is warped and all derivatives are computed on it, so multi-UA statistics are exact (no aggregation of percentiles). Pixel-centre rule (no exactextract); `ua_smaller_than_cell` fallback to all-touched. |
| Stage 11-13 | `build`: version id `cd-<hash>` (no date, so identical inputs give the identical id). Training tables contain eligible rows only; `observations_all` keeps everything. |
| Not yet | OSM access features (stages 9-10), review sheets for low-confidence cells, structured JSONL logs, locks. |

Answers to §15.3 (from the live service): native CRS Web Mercator (wkid 102100, so `SHAPE__Area` is ~2.2× too large at 47° N); `maxRecordCount` 2000; 529 220 features; `an` takes the values 2017-2026; `spr` is in hectares (UA 184, OS Mara: `spr` 0.3, recomputed 0.302 ha); `directie` holds county codes (`MM`), `ocol` uses underscores (`Baia_Sprie`), `up` is a double. Not every district is present (e.g. OS Poieni, MM).

The `DEM/` exports from Copernicus Browser (`DEM_(Raw)`, `Topographic`, 90 m resampled to ~580 m) are unusable as elevation: the raw export is UINT16 with values clipped at 65535 for ~99 % of land pixels. `dem.source = "file"` refuses such files; the default `glo30` downloads the 30 m tiles instead.

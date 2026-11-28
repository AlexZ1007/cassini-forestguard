# ForestGuard

Detects illegal logging in a Romanian border county and reconstructs the timber journey
(cut area, vehicle, deposit, next vehicle, border). See [docs/SPECS.md](docs/SPECS.md) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

**Status:** project skeleton. The API serves mock data (3 fictional cases near Maramures) from
`backend/src/forestguard/api/fixtures.py`; the pipeline stages and ingest modules are stubs.

## Requirements

- [uv](https://docs.astral.sh/uv/) (Python 3.12 is fetched automatically)
- Node.js 22+ and npm

## Backend (FastAPI, port 8000)

```bash
cd backend
uv sync
uv run forestguard serve          # http://localhost:8000, docs at /docs
uv run forestguard --help         # run | stage | serve (run/stage are stubs)
```

Thresholds live in `backend/config.toml` (override the path with `FORESTGUARD_CONFIG`).

### Tests and lint

```bash
cd backend
uv run pytest
uv run ruff check
```

## Frontend (Vite + React, port 5173)

```bash
cd frontend
npm install
npm run dev        # http://localhost:5173, proxies /api to http://localhost:8000
npm run build      # type-check + production build
npm run lint
```

Start the backend first; otherwise the UI shows "API unreachable".

## Harvesting cost dataset (`forestguard costdata`)

Builds the training dataset of [docs/COST_DATASET_SPEC.md](docs/COST_DATASET_SPEC.md) from the
SEAP extractor output in `data/CSV/seap_*.csv`. Settings: `backend/costdata.toml`.

```bash
cd backend
uv run forestguard costdata run        # all stages; unchanged stages are skipped
uv run forestguard costdata status     # row counts + latest dataset version
uv run forestguard costdata run --offline   # use cached ArcGIS pages / DEM tiles only
```

| Stage | Command | Output (`data/costdata/`) |
|---|---|---|
| 1 Ingest CSV -> typed Parquet (OCR numbers repaired + flagged) | `ingest` | `20_extracted/{documents,pages,lots,assortments,catalog,deviz_lines}.parquet` |
| 2 Lot observations: RON/m³ exploitation + transport, volumes, species | `observations` | `30_interim/economic_observation*.parquet` |
| 3 UA polygons from gis.mmap.ro (cached per district), matching | `parcels` | `30_interim/forest_unit.parquet` (GeoParquet, EPSG:3844), `obs_ua_link.parquet`, `match_review.csv` |
| 4 Copernicus GLO-30 tiles (downloaded on demand) -> terrain features | `terrain` | `50_features/ua_terrain.parquet` |
| 5 Join, QA flags, splits, export | `build` | `60_datasets/<cd-hash>/train_exploitation.parquet`, `train_transport.parquet`, `observations_all.parquet`, `DATACARD.md` |

Adding data: drop more rows or files (`seap_devize_operatii_2.csv`, …) into `data/CSV/` and
rerun. A PDF's id is its sha256 from `seap_fisiere_index.csv` or `seap_pagini_ocr.csv`
(otherwise it comes from the file name and rows carry `doc_not_in_index`). The CSVs come from
the OCR step in [ocr_pipeline/](ocr_pipeline/README.md) (scans -> vision model on OpenRouter);
run with `--csv-dir ocr_pipeline/output` to use its output. Lots whose parcel is not in the ArcGIS layer are
listed in `30_interim/match_review.csv`; give them a location in
`data/CSV/manual/parcel_locations.csv` (`lot_code,os,up,ua,lat,lon,radius_m,wkt,note`, WGS84).
Fill `backend/src/forestguard/costdata/reference/price_index.csv` to deflate targets; until then
targets are nominal RON and flagged `not_deflated`.

## Docker

```bash
docker compose up --build   # web on http://localhost:8080 (nginx, proxies /api), api on :8000
```

## Data layout

`data/` is git-ignored and mounted into the `api` container. Not used by the mock API yet.

```
data/
├── raw/       # as downloaded / delivered (CSV accepted)
├── curated/   # COG rasters and (Geo)Parquet: tachograph, toll, permits, deposits, borders, vehicles
└── runs/      # one folder per pipeline run: manifest.json, per-stage outputs, overlays
```

Details: [ARCHITECTURE.md section 3](docs/ARCHITECTURE.md#3-storage).

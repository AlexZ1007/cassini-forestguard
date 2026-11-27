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

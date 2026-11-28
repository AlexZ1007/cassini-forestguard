ForestGuard backend: FastAPI + pipeline. See the repository README.

## Harvesting cost model

Supervised model behind the Predictor (plan: `docs/COST_MODEL_PLAN.md`). It trains from the cost
dataset exports (`data/costdata/60_datasets/<version>/train_{exploitation,transport}.parquet`) and
predicts P10/P50/P90 harvesting cost in RON/m3 for a polygon. Models live under
`data/costmodel/models/<model_id>/` (`model.joblib`, `model_card.json`, `metrics.json`,
`predictions_*.parquet`, `plots/*.png`, `REPORT.md`); an `ACTIVE_<task>` file marks the model served
by the API. Settings: `[costmodel]` in `costdata.toml`; `FORESTGUARD_COSTMODEL_DIR` overrides the
models directory.

```
uv run forestguard costmodel train [--dataset cd-...|LATEST] [--task exploitation|transport|all] [--force]
uv run forestguard costmodel evaluate <model_id> [--dataset cd-...] [--split test|train|all]
uv run forestguard costmodel list
uv run forestguard costmodel activate <model_id> [--force]
uv run forestguard costmodel predict --geojson area.geojson [--task ...] [--volume-net-m3 ... --ds-code ...]
```

`train` refuses (and writes nothing) when a task has fewer than `min_rows` eligible rows (default
30) or fewer than 3 districts; `--force` writes a model flagged `insufficient_data` that cannot be
activated without `activate --force`. Training never activates a model.

API (all under `/api/costmodel`):

| Endpoint | Purpose |
|---|---|
| `GET /models` | Registered models with headline metrics and `active` / `insufficient_data` flags |
| `GET /models/{model_id}` | Model card, full metrics, plot names |
| `GET /models/{model_id}/plots/{name}` | Report PNG |
| `POST /predict` | `{geometry, tasks?, stand?}` -> per task `{model_id, p10, p50, p90, unit, drivers, flags}` plus terrain features |
| `POST /predict/batch` | FeatureCollection (<= 200 features) -> one result or error per feature |

Errors: `503` no active model for a requested task, `422` invalid geometry / too large / no DEM
coverage, `502` DEM tiles unavailable. Terrain features are computed server-side with the costdata
code path (`DemSource.window` + `terrain_features`), so they match the training `agg_*` columns.

## Satellite loss detection (stage 1) and the full pipeline

Stage 1 compares two Sentinel-2 snapshot rasters in `data/snapshots/`
(`sentinel2_forest_<label>.tif`, band 1 NDVI, band 2 NBR, 100 m EPSG:3035, `-9999` = no clean
observation; written by `scripts/fetch_sentinel_snapshot.py` / `scripts/pt_mai.py`). A 100 m cell is
a loss candidate when NDVI drops by more than `NDVI_DROP`, NBR drops by more than `NBR_DROP` and NDVI
after is below `NDVI_AFTER_MAX`; groups of at least `MIN_CELLS` 8-connected cells become loss polygons
(`[stage1]` in `config.toml`). Results are cached per snapshot pair in `data/snapshots/loss_cache/`
(parquet + GeoJSON + summary JSON, keyed by the rasters and thresholds).

```
uv run forestguard run --before 2026_05_MAI --after 2026_07_IULIE   # stage 1 -> 2-4 -> 5, new run folder
uv run forestguard stage 1 --run-dir data/runs/<id>                 # stage 1 only (params.json or two newest)
```

`before` / `after` take a snapshot label or a date (`2026-05`, `2026-05-20`). The API serves the newest
run under `data/runs/`, so the dashboard map shows the new zones after a refresh. `POST /api/runs`
runs the same pipeline in the background.

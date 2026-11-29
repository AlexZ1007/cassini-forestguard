# Plan: search a comună, scan nearby forest, rank zones by profit

**Date:** 2026-11-28 · **Status:** in progress

## Feature

On the Predictor page (`/predictor`) the user types a **comună** name and picks a result.
The map flies to it and drops a marker. The app then scans the forest within the chosen
radius in 500 m cells, scores every forest cell with the trained cost model, and ranks the
cells by **estimated profit**.

## What already exists (reuse it)

| Piece | Where | What it does |
|---|---|---|
| Predictor page | `frontend/src/pages/Predictor.tsx`, `frontend/src/predictor/*` | Picks a centre and radius, builds 500 m cells, gets forest cover (Sentinel-2 land cover), slope (Terrarium), OSM roads, protected areas and sawmills, and ranks cells with a **client-side heuristic** (`engine.ts`). |
| Cost model API | `backend/src/forestguard/api/routes/costmodel.py` | `POST /costmodel/predict` and `/predict/batch` take polygons. They compute GLO-30 terrain with the same code as the dataset, then return P10/P50/P90 RON/m³ per task (`exploitation`, `transport`) with drivers and flags. |
| Model registry | `backend/src/forestguard/costmodel/` | `forestguard costmodel train / activate`. It trains from `60_datasets/<version>/train_<task>.parquet` + `schema.json`. **No model is trained yet**, so the API answers 503 today. |
| Synthetic data | `data/costdata/70_synthetic/syn-v1/` | 1 500 rows from `backend/scripts/gen_synthetic_costdata.py`. |

What is missing: comună search, a trained **active** model in the registry, a way to send
details per cell (each cell has its own skid and haul distance), the profit calculation, and
the UI that shows it.

## API contract (shared by the backend and frontend agents)

### `GET /geo/comune?q=<text>&limit=8`

This is a proxy to Nominatim (`countrycodes=ro`, `format=jsonv2`, `addressdetails=1`). It
filters to administrative places: village, commune, town, city, or `boundary=administrative`
with admin_level 8 or lower. It sends a generic `User-Agent: ForestGuard/0.1` with no personal
data. It caches answers in memory and allows at most 1 request/s upstream.

```json
[{"name": "Moisei", "county": "Maramureș", "label": "Moisei, Maramureș", "lon": 24.53, "lat": 47.65, "bbox": [w, s, e, n]}]
```

- `q` shorter than 2 characters → `[]`.
- Upstream failure → 502.

### `POST /costmodel/scan`

Request (FeatureCollection of the forest cells the frontend already built):

```json
{
  "features": [
    {"id": "c_12_7", "geometry": {"type": "Polygon", "coordinates": [...]},
     "properties": {"forest_fraction": 0.82, "skid_m": 640, "haul_km": 23.5}}
  ],
  "stand": {"harvest_year": 2026}
}
```

Response:

```json
{
  "model_ids": {"exploitation": "...", "transport": "..."},
  "assumptions": {"timber_price_ron_m3": 330, "standing_volume_m3_ha": 280, "harvest_share": 0.25},
  "items": [
    {"id": "c_12_7",
     "exploit": {"p10": 120, "p50": 141, "p90": 165},
     "transport": {"p10": 15, "p50": 21, "p90": 30},
     "profit_ron_m3": {"p10": 135, "p50": 168, "p90": 195},
     "volume_m3": 1435,
     "profit_total_ron": 241080,
     "drivers": [{"feature": "agg_slope_mean", "label": "...", "impact": 9.3}],
     "flags": [],
     "terrain": {"agg_slope_mean": 18.2},
     "error": null}
  ]
}
```

- Per cell, `skid_m` → `extraction_distance_m`, and `haul_km` → the transport distance feature.
  These override the shared `stand` values. A field the model does not use is simply ignored.
- `profit_ron_m3.p50 = price − exploit.p50 − transport.p50`.
- `profit_ron_m3.p10 = price − exploit.p90 − transport.p90` (pessimistic).
- `profit_ron_m3.p90 = price − exploit.p10 − transport.p10` (optimistic).
- `volume_m3 = cell_area_ha × forest_fraction × standing_volume_m3_ha × harvest_share`.
- `profit_total_ron = profit_ron_m3.p50 × volume_m3`.
- The assumptions live in `[costmodel.profit]` in `costdata.toml`, with defaults in code, and
  are returned in every response.
- If no transport model is active, transport is `null` and profit uses exploitation only
  (flag `no_transport_model`).
- Limit: `max_batch` (200) cells. A cell that fails gets `error`; a DEM outage → 502; no
  active exploitation model → 503.

## Steps

| Step | Owner | Runs with |
|---|---|---|
| B1 Register the synthetic dataset, train and activate the models | Sonnet 5.5 / medium | in parallel with F1 |
| B2 `/geo/comune` and `/costmodel/scan` + tests | same agent, after B1 | in parallel with F1 |
| F1 Comună search + model-based ranking in the Predictor | Sonnet 5.5 / medium | in parallel with B1–B2 |
| V Run both servers, test end to end (e.g. Moisei, Borșa), screenshot | Opus | after both |

### B1 – Model in the registry

1. `backend/scripts/export_synthetic_dataset.py`: write `data/costdata/60_datasets/syn-v1/`
   from `70_synthetic/syn-v1`:
   - `train_exploitation.parquet` and `train_transport.parquet` with the columns the registry
     expects: `target`, `split`, `cv_fold`, `group_os`, `train_eligible=True`,
     `sample_weight_dedup=1`, plus the features. Read `costmodel/train.py` and `evaluate.py`
     for the exact column names.
   - `schema.json` in the same format as `cd-c125283c5f34/schema.json`, with role `F` only for
     the contract features.
   - Leakage columns (vmt, apv price, contract value) and `target_exploitation_noiseless` are
     left out, or given role `X`/`M`.
   - Add a `manifest.json` / `DATACARD.md` marked **synthetic**.
   - **Do not change `LATEST`.**
2. Make sure the terrain feature names the inference produces (`agg_*` from `TERRAIN_COLS`)
   cover the terrain features the model trains on. If the synthetic data has `agg_*` columns
   the inference does not produce, drop them from the features. A feature that is always null
   at inference makes the model worse.
3. Make sure the transport training table has the distance feature that `haul_km` maps to.
4. Run `forestguard costmodel train --dataset syn-v1 --task all`, then `activate` both models.
   Mark them as synthetic in the model card if the registry has a field for it.

### B2 – Endpoints

- `backend/src/forestguard/api/routes/geo.py` (new) for `/geo/comune`. Register it in
  `api/main.py`.
- `/costmodel/scan` in `routes/costmodel.py`. It reuses `inference.parse_geometry`,
  `terrain_for`, `build_row` and `predict_row`, and adds the per-cell properties. New pydantic
  schemas go in `api/schemas.py`.
- Tests in `backend/tests/`: a fake Nominatim (monkeypatch the HTTP call), and scan with a
  fake DEM and fake model in the style of the existing costmodel tests. Run the full
  `pytest -q`.

### F1 – Frontend

- **Search box** at the top of the Predictor side panel:
  - Debounced at 300 ms, using `/api/geo/comune`, with a keyboard-navigable result list.
  - Choosing a result flies the map to the point (zoom to the bbox), puts a marker there,
    and calls `run(center, radiusKm)`.
  - Clicking on the map still works as before.
- **Scoring:** after `analyzeArea` returns, send the `scored` (forest, non-protected) cells
  to `/api/costmodel/scan`, with `skid_m = cell.skidM` and `haul_km = cell.haulKm`.
  - Show progress ("Scoring N cells with the cost model").
  - If there are more than 200 cells, send the 200 with the highest forest cover.
- **Ranking:** order cells by `profit_total_ron`, and colour the map by `profit_ron_m3.p50`.
  - List rows show rank, profit per m³ (P50 with the P10–P90 range), total profit, exploitation
    cost and transport cost.
  - The detail panel shows model drivers and assumptions.
- **Fallback:** if the scan returns 503/502 or fails, keep the current heuristic ranking and
  show a warning saying so.
- **Wording:** replace the panel note to say the costs come from a model trained on
  **synthetic data** (syn-v1) and the timber price and volume are assumptions.
- **Code organisation:** API calls go in `frontend/src/api/client.ts` / `hooks.ts`, types in
  `api/types.ts`. Keep the current page structure and CSS conventions.
- **Checks:** `npm run build` and `npm run lint` must pass.

## Done when

- [ ] Typing "Moisei" lists Moisei, Maramureș; choosing it moves the map and starts the scan
- [ ] Forest cells near the point are ranked by model-based profit, with cost ranges
- [ ] Backend tests pass; frontend builds and lints
- [ ] Without an active model, the page still works with the heuristic and a warning

## Limits

- Costs come from a model trained on synthetic data, so the ranking reflects the formula in
  `gen_synthetic_costdata.py`.
- Timber price and standing volume are flat assumptions, not data per cell. Species and stand
  volume per cell are unknown.
- Nominatim is an external service with a usage policy (≤ 1 request/s). It is fine for a demo;
  for production, switch to a local SIRUTA commune list.

# Case evidence pack export

Extends N3 (every case keeps links to its evidence) and B5 (each case is viewable separately). On a case page, the investigator clicks **Download evidence pack** and gets one zip that holds everything behind the case's conclusion, plus a PDF report a non-technical reader can follow.

## 1. User flow

1. `/cases/{id}` shows a **Download evidence pack** button next to *Replay*.
2. The click calls `GET /api/cases/{id}/evidence.zip` and the browser saves `forestguard-case-{id}-{YYYYMMDD}.zip`.
3. While the pack is being built the button reads "Preparing…". On an error it shows the API message.

## 2. Zip layout

```
forestguard-case-{id}/
├── report.pdf                 # human-readable report (section 4)
├── manifest.json              # what's in the pack, sources, hashes, generator version
├── case.json                  # CaseDetail as served by the API
├── score_breakdown.json       # factor -> points, plus the severity formula text
├── zone.geojson               # loss polygon (WGS84) with area, method, dates, coverage
├── permits.geojson            # permit points + 100 m circles (PERMIT_RADIUS_M) checked
├── journey.geojson            # legs as LineStrings (with per-vertex ts), stops, hand-offs, border events
├── vehicles/
│   └── {vehicle_id}/
│       ├── tachograph.csv     # route points: ts, lon, lat (+ speed etc. when raw data is available)
│       ├── toll_passages.csv  # gantry_id, ts, lon, lat, matched
│       ├── gaps.csv           # tachograph gaps (tamper evidence)
│       └── stops.csv
├── imagery/                   # only when the run has overlays (P1.7)
│   ├── before.png  after.png  delta.png   # cropped to zone bbox + margin
│   └── bounds.json
└── map.png                    # rendered overview: zone, permit circles, routes, stops
```

`manifest.json` lists each file with its sha256, the case id, the run id (if known), the generated-at timestamp, the config snapshot (when a run manifest exists), and one `missing` entry per item that wasn't available, with the reason (e.g. `"imagery": "run has no overlays"`). A pack never fails because optional evidence is missing.

## 3. Backend

**New package** `backend/src/forestguard/evidence/`:

| File | Role |
|---|---|
| `sources.py` | `EvidenceSource` protocol: `case(id)`, `journey(id)`, `vehicle_trace(vehicle_id)`, `run_dir()`. The default implementation uses the same functions the API routes use today (`api.fixtures`). This is the single place to change when routes move to real run data. |
| `pack.py` | `build_evidence_pack(case_id, source, cfg) -> bytes` builds the zip in memory using fixed file order and ZIP timestamps. The generated timestamp, map tiles and available road routes can change between exports. |
| `geo.py` | Model → GeoJSON / CSV converters, plus permit circles via a shapely buffer in a metric projection (or an approximate metres → degrees buffer documented as such). |
| `render.py` | Draws a dark Web Mercator case map with OpenTopoMap roads and places, Mapzen terrain relief, amber road routes, and a scale and legend. Tiles are cached in `~/.cache/forestguard/tiles`. Set `FORESTGUARD_BASEMAP_URL` to override the context tiles and `FORESTGUARD_BASEMAP_ATTRIBUTION` to set their credit, or set the URL to `off` for the offline grid. Also crops imagery from `runs/{run}/overlays/` when present. |
| `roads.py` | Uses OSRM to estimate road routes between the stored endpoints and show the road distance on the map. The public demo router is used for synthetic trips. Set `FORESTGUARD_OSRM_URL` to an OSRM route endpoint ending in `/route/v1/driving`, or to `off` to disable routing. Unroutable legs show the recorded path in the map legend. |
| `report.py` | `report.pdf` generated with **fpdf2** (pure Python, embeds PNG; no system libraries, works on Windows). |

**Route:** `backend/src/forestguard/api/routes/evidence.py`, `GET /api/cases/{case_id}/evidence.zip`, returns a `Response` with `media_type="application/zip"` and `Content-Disposition: attachment; filename=...`. Unknown case → 404. Register it in `api/main.py`.

**Dependencies:** `fpdf2`, `pillow` (`uv add`).

## 4. PDF report

1. The first page shows the case title, export time, severity score, cleared area, permit coverage and classification. The case map and satellite detection details follow.
2. Satellite thumbnails appear when available. The permit table lists IDs, issue dates and volumes, followed by the search criteria.
3. The journey timeline shows time, event, vehicle and location or route. Deposit stops, timber handoffs and border crossings appear in bold.
4. The vehicle table groups IDs and plates and highlights flagged vehicles. Short notes list unmatched toll passages and tachograph gaps.
5. The severity breakdown lists each factor's points and highlights the total. File checksums are available in `manifest.json`.
6. Every page includes a page number and a pseudonymisation note for holder and plate fields. A synthetic vehicle data notice appears when relevant.

## 5. Frontend

- `frontend/src/api/client.ts`: `evidencePackUrl(id)` (plain URL; downloading with `fetch` → blob → object URL gives proper error handling).
- `frontend/src/pages/CaseDetail.tsx`: **Download evidence pack** button beside *Replay*, with "Preparing…" and error states.
- No other frontend changes.

## 6. Tests

`backend/tests/test_evidence.py`:
- Every fixture case builds a zip; the zip contains the required files; `manifest.json` hashes match the file contents.
- `case.json` round-trips through `CaseDetail`; the GeoJSON files are valid FeatureCollections in WGS84 ranges.
- `report.pdf` starts with `%PDF` and has more than one page; its extracted text contains the case id and the severity.
- Missing imagery shows up as a `missing` entry, not an error.
- Deterministic: two builds give the same file list and the same hashes, `manifest.json` excepted.
- API: `GET /api/cases/{id}/evidence.zip` → 200, `application/zip`, attachment header; unknown id → 404.

## 7. Out of scope (for now)

- Digital signatures or chain-of-custody timestamps (a later step could sign `manifest.json`).
- Raw tachograph rows read straight from `data/curated` when no run data exists. Once `sources.py` points at real runs, the per-vehicle CSVs get the full D3 columns.
- Localised (Romanian) report text.

## Done when

- The button on a case page downloads a zip with the layout above and a readable multi-page PDF.
- `uv run pytest` is green, including `test_evidence.py`; `npm run build` passes.
- The only edits to existing files are: router registration in `api/main.py`, the button in `CaseDetail.tsx`, the helper in `client.ts`, and dependencies in `pyproject.toml` / `uv.lock`.

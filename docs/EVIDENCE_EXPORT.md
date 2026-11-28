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
| `pack.py` | `build_evidence_pack(case_id, source, cfg) -> bytes` builds the zip in memory and returns it, deterministically (fixed file order and zip timestamps, so identical inputs give identical bytes apart from `generated_at`). |
| `geo.py` | Model → GeoJSON / CSV converters, plus permit circles via a shapely buffer in a metric projection (or an approximate metres → degrees buffer documented as such). |
| `render.py` | `map.png` drawn with Pillow (simple equirectangular projection fitted to the case bbox), plus imagery crops from `runs/{run}/overlays/` when present. | The map is drawn on an **OpenTopoMap basemap** (Web Mercator tiles, cached in `~/.cache/forestguard/tiles`). `FORESTGUARD_BASEMAP_URL` sets another `{z}/{x}/{y}` source (or `off`), with its credit in `FORESTGUARD_BASEMAP_ATTRIBUTION`. Offline, it falls back to a plain grid. |
| `report.py` | `report.pdf` generated with **fpdf2** (pure Python, embeds PNG; no system libraries, works on Windows). |

**Route:** `backend/src/forestguard/api/routes/evidence.py`, `GET /api/cases/{case_id}/evidence.zip`, returns a `Response` with `media_type="application/zip"` and `Content-Disposition: attachment; filename=...`. Unknown case → 404. Register it in `api/main.py`.

**Dependencies:** `fpdf2`, `pillow` (`uv add`).

## 4. PDF report

1. **Header:** "ForestGuard – Case {id}: {title}", generated timestamp, run id, a **severity badge** (0–100) and the classification.
2. **Summary paragraph** in plain language, built from the data, e.g. "A 4.2 ha forest area was cleared between 2026-07-01 and 2026-07-15 with 0 % permit coverage. 2 vehicles stopped at the site; timber reached deposit D-12 and was handed to vehicle V-88, which crossed the border at Halmeu on 2026-07-18."
3. **Map overview** (`map.png`).
4. **Deforestation evidence:** area, dates, detection method, Δ value, confidence, and before/after imagery thumbnails when available.
5. **Permit check:** coverage %, table of checked permits (id, emitted date, volume), and the classification rule applied (thresholds from config).
6. **Vehicles:** table with plate, class, toll consistency and tamper flag, plus a short note on each tamper flag (unmatched gantry / gap of N min).
7. **Journey timeline:** chronological table of legs, stops (deposit / border / other), hand-offs (with score) and border events.
8. **Score breakdown:** each factor with its points and a one-line explanation, then the total.
9. **Evidence index:** each file in the zip with its sha256, so the PDF can be checked against the data.
10. Footer on every page: page x/y, "Synthetic vehicle data – for demonstration" while the tachograph/toll data is synthetic, and a pseudonymisation note for SUMAL holder/plate fields.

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

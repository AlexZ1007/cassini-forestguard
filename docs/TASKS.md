# Subagent task list

Two parallel subagents — **Sonnet 5.5, effort: medium**. Each owns its own files; neither edits the other's. Shared contract = the minimum schemas in [SPECS.md §2](SPECS.md#minimum-schemas) and the view names in the table below.

| View (DuckDB) | Source file | Spec |
|---|---|---|
| `tachograph` | `data/curated/tachograph/day=*/*.parquet` | D3 |
| `toll` | `data/curated/toll/day=*/*.parquet` | D4 |
| `sumal_permits` | `data/curated/sumal_permits.parquet` | D5 |
| `deposits` | `data/curated/deposits.parquet` | D6 (warehouses) |
| `vehicles` | `data/curated/vehicles.parquet` | D8 |

---

## Agent 1 — CSV ingest pipeline + lookup store

**Owns:** `backend/src/forestguard/ingest/convert.py`, `backend/src/forestguard/store/duck.py`, `docs/tables.md`, `backend/tests/test_ingest.py`, `backend/tests/fixtures/csv/*`, the `ingest` command in `cli.py`.

- [x] **Write `docs/tables.md`** — one section per CSV kind (`tachograph`, `toll`, `sumal`, `deposits`, `vehicles`): expected CSV header, column type, nullable, units / format (UTC ISO-8601 timestamps, WGS84 lon/lat), validation rule, and the curated Parquet output path + partitioning. For SUMAL add the source-column → canonical-column mapping table and which fields are pseudonymised (`holder`, plates).
- [x] **Sample CSVs** — small hand-made fixtures per kind in `backend/tests/fixtures/csv/` (10–50 rows, incl. a few deliberately bad rows).
- [x] **`convert_csv(src, dest, kind)`** — read CSV with DuckDB, map/rename columns, cast types, validate:
  - reject rows with missing/invalid coords or timestamps; write rejects to `<dest>.rejects.csv` and return a count report.
  - SUMAL: map real export column names → D5 schema (mapping in one dict, documented in `tables.md`); pseudonymise `holder` / plate with a salted hash (salt from config/env).
  - tachograph & toll: write partitioned by `day=YYYY-MM-DD`, tachograph sorted by `(vehicle_id, ts)`.
  - point tables (sumal, deposits): write GeoParquet with a `geom` POINT column (EPSG:4326).
- [x] **`store/duck.py`** — `connect(data_dir)` returns a DuckDB connection with `spatial` loaded and the five read-only views above registered (`read_parquet(..., hive_partitioning=true)`). Missing files → view skipped with a warning, not a crash.
- [x] **Lookup helpers** in `store/duck.py` (pure SQL, bbox prefilter then `ST_*`):
  - `permits_near(con, geom, radius_m, t_from, t_to)`
  - `tacho_points_in(con, bbox, t_from, t_to, vehicle_id=None)`
  - `toll_passages(con, vehicle_id, t_from, t_to)`
  - `deposits_near(con, geom, radius_m)`
  - `vehicle_info(con, vehicle_ids)`
- [x] **CLI** — `uv run forestguard ingest --kind <kind> --src <csv>` (and `--all <dir>`).
- [x] **Tests** — convert each fixture, assert row counts / rejects / types / partitions; each lookup helper returns the expected fixture rows. `uv run pytest` green.

**Done when:** every CSV kind converts, `tables.md` matches the code, lookups are tested.

---

## Agent 2 — Deforestation-zone lookup process (simulated inputs)

**Owns:** `backend/src/forestguard/pipeline/zone_lookup.py` (new), `backend/src/forestguard/pipeline/simulated.py` (new), `backend/tests/test_zone_lookup.py`, `backend/tests/fixtures/sim/*`. Does **not** touch `ingest/` or `store/`.

- [x] **Simulated inputs (`simulated.py`)** — seeded generator that writes, in the D3–D8 schemas from SPECS §2 (Parquet, same paths as the table above, into a temp `data_dir`):
  - 3–5 loss areas (polygons in Maramureș, P1.6 fields) — this stands in for stage 1 output until Copernicus is wired.
  - permits: one fully covering a zone (legal), one partly (partial), none for the rest (illegal).
  - deposits (one unregistered), vehicle registry, tachograph traces with stops at zones + deposits, toll passages (incl. one unmatched / one tacho gap for tamper).
  - mirror the three D-S3 scenarios so outputs have a known answer (`expected.json`).
- [x] **Own minimal reader** — until Agent 1 lands, open DuckDB directly in `zone_lookup.py` behind a tiny interface (`Lookups` protocol with the same five function names as Agent 1's helpers) so it can be swapped for `store/duck.py` later.
- [x] **Lookup flow for one zone** — `lookup_zone(zone, lookups, cfg) -> ZoneReport`:
  1. **Permits** — permits within `[t_before − 30d, t_after]`, 100 m circles, coverage, classify legal/partial/illegal (P2.1–P2.6).
  2. **Tachograph** — stops (speed < 3 km/h, ≥ 20 min) within zone + 2 km in `[t_before, t_after + 7d]` → candidate vehicles + route to +5 days (P3.1–P3.4).
  3. **TollRo** — match passages to route (300 m, ±10 min), `toll_consistency`, tamper flag for unmatched passages / gaps > 30 min (P3.5–P3.6).
  4. **Deposits** — classify each route stop deposit (150 m) / other; for deposit stops find hand-off vehicles leaving within 72 h (P4.1, P4.3–P4.4).
  5. **Vehicles** — enrich with registry class/capacity.
  - Thresholds from `config.toml` via `forestguard.config`, no hard-coded numbers.
- [x] **Run over all zones** — `lookup_all(data_dir, run_dir)` writes `s2_risk_zones.parquet`, `s3_candidates.parquet`, `s3_toll_checks.parquet`, `s4_stops.parquet`, `s4_handoffs.parquet` per ARCHITECTURE §3. Legal zones stop after step 1.
- [x] **Tests** — on the simulated data: classifications match `expected.json`, the planted vehicles/deposits/hand-offs are found, the tamper case is flagged, legal hauls produce no risk zone. Deterministic across two runs (P5.6).

**Done when:** `uv run pytest tests/test_zone_lookup.py` passes on simulated data; swapping to real data later = replace simulated loss areas + point `Lookups` at `store/duck.py`.

---

## After both finish (main session)
- [x] Swap Agent 2's reader for Agent 1's `store/duck.py` helpers (`StoreLookups`); simulated permits/deposits now written as GeoParquet like `convert.py`.
- [x] Wire `zone_lookup` into `pipeline/s2_permits.py`–`s4_stops.py` / `runner.py`; CLI `stage` and `simulate` commands.
- [x] Hand-off decay + class weights moved to `config.toml` `[stage4]`.
- [x] Border stops / border events (P4.1 border, P4.2): D7 `borders` / `border_crossings` views + `border_crossings_near` / `border_geometry` helpers; `s4_border_events.parquet`.
- [x] Multi-hop hand-offs (`s4_hops.parquet`, up to `MAX_HOPS` deposits) and journeys + cases (stage 5, P5.1-P5.6: `s5_journeys.parquet`, `s5_cases.parquet`).
- [ ] Run manifest (N2).
- [x] API serves the newest run (`api/data.py`); `POST /api/runs` runs the pipeline in the background (`aoi="simulated"` until stage 1 exists).
- [ ] Stage 1 (Copernicus loss detection) and D7 ingest for real borders.
- [ ] 3D replay page (F2) is still a placeholder in this checkout.

# Curated tables

CSV sources are converted once to (Geo)Parquet by `forestguard ingest` (`ingest/convert.py`) and read through DuckDB views (`store/duck.py`). Schemas follow [SPECS.md §2](SPECS.md#minimum-schemas) (D3-D8); this file is the exact contract implemented by the code.

## Conventions

- **Timestamps**: any ISO-8601 / `YYYY-MM-DD[ HH:MM:SS]` string; offsets are converted to **UTC**. Stored as `TIMESTAMP` (naive, always UTC). A date-only value means 00:00 UTC.
- **Coordinates**: WGS84 decimal degrees, `lon` in [-180, 180], `lat` in [-90, 90], dot as decimal separator.
- **Header matching** is case- and whitespace-insensitive. Extra CSV columns are ignored. A missing *required* column aborts the conversion (`ValueError`); a missing nullable column becomes all-NULL.
- **Validation**: a row failing any rule below is not written to Parquet; it goes to `<dest>.rejects.csv` (original columns + `reject_reason`). `convert_csv` returns a `ConvertReport(kind, src, dest, rows_in, rows_ok, rows_rejected, rejects_path)`. For partitioned kinds `<dest>` is the directory, so the file is `…/tachograph.rejects.csv` next to it.
- **Nullable fields** with an unparseable value are stored as NULL (not rejected), unless stated otherwise.
- **Point tables** (`sumal`, `deposits`) are GeoParquet (`geo` metadata, `geom` = `POINT`, CRS84 / EPSG:4326) and also keep plain `lon`/`lat` columns for the cheap bounding-box prefilter.
- **Pseudonymisation**: `substr(sha256(salt || NORMALISED), 1, 16)` where NORMALISED = value with every non-alphanumeric character removed, upper-cased (so `MM01 ABC` = `MM01ABC`). Salt = env `FORESTGUARD_SALT` (dev default if unset; set it in production). Python twin: `ingest.convert.pseudonymise`.
- Output paths are relative to `<data_dir>/curated/`; default `data_dir` is `data` (`--data-dir`).

CLI:

```
uv run forestguard ingest --kind tachograph --src raw/tacho.csv [--data-dir data]
uv run forestguard ingest --all data/raw          # every <kind>*.csv in the folder
```

---

## tachograph [D3]

Output: `tachograph/day=YYYY-MM-DD/<csvstem>_0.parquet` (Hive partitions by **UTC day** of `ts`); rows sorted by `(vehicle_id, ts)`. View `tachograph` also exposes `day` (DATE).

| Column | Type | Null | Notes / validation |
|---|---|---|---|
| `vehicle_id` | VARCHAR | no | reject if empty |
| `ts` | TIMESTAMP (UTC) | no | reject if unparseable |
| `lon` | DOUBLE | no | reject if missing / out of range |
| `lat` | DOUBLE | no | reject if missing / out of range |
| `speed_kmh` | DOUBLE | no | reject if missing or < 0 |
| `heading` | DOUBLE | yes | degrees, 0-360 |
| `driver_card_id` | VARCHAR | yes | |
| `activity` | VARCHAR | yes | `drive`, `rest`, `work`, `available` (case-insensitive); any other value rejects the row |

## toll [D4]

Output: `toll/day=YYYY-MM-DD/<csvstem>_0.parquet`, partitioned by UTC day of `ts`, sorted by `(vehicle_id, ts)`. View also exposes `day`.

| Column | Type | Null | Notes / validation |
|---|---|---|---|
| `vehicle_id` | VARCHAR | no | reject if empty |
| `plate` | VARCHAR | no | reject if empty (not pseudonymised: synthetic data) |
| `gantry_id` | VARCHAR | no | reject if empty |
| `gantry_lon` | DOUBLE | no | reject if missing / out of range |
| `gantry_lat` | DOUBLE | no | reject if missing / out of range |
| `ts` | TIMESTAMP (UTC) | no | reject if unparseable |
| `road` | VARCHAR | yes | |
| `direction` | VARCHAR | yes | |

## sumal (permits) [D5]

Output: `sumal_permits.parquet` (GeoParquet, one file), sorted by `(emitted_at, permit_id)`.

| Column | Type | Null | Notes / validation |
|---|---|---|---|
| `permit_id` | VARCHAR | no | reject if empty |
| `emitted_at` | TIMESTAMP (UTC) | no | reject if unparseable |
| `lon` | DOUBLE | no | reject if missing / out of range |
| `lat` | DOUBLE | no | reject if missing / out of range |
| `volume_m3` | DOUBLE | yes | |
| `species` | VARCHAR | yes | |
| `holder` | VARCHAR | yes | **pseudonymised** (salted hash) |
| `vehicle_id` | VARCHAR | yes | **pseudonymised** hash of the vehicle plate in the export (`pseudonymise(plate)`); the raw plate is never stored |
| `geom` | GEOMETRY (POINT, EPSG:4326) | no | derived from `lon`,`lat` |

**Source column → canonical column** (dict `SUMAL_COLUMNS` in `ingest/convert.py`; the first alias found in the CSV header wins; the canonical name itself is always accepted). The Romanian aliases are the expected SUMAL export names; extend the dict if the real export differs.

| Canonical | Accepted source headers |
|---|---|
| `permit_id` | `Nr. aviz`, `Numar aviz`, `NUMAR_AVIZ` |
| `emitted_at` | `Data emitere`, `Data emiterii`, `DATA_EMITERE` |
| `lon` | `Longitudine`, `Long`, `X` |
| `lat` | `Latitudine`, `Lat`, `Y` |
| `volume_m3` | `Volum (mc)`, `Volum total`, `VOLUM_MC` |
| `species` | `Specie`, `Specii` |
| `holder` | `Beneficiar`, `Titular`, `Detinator` (pseudonymised) |
| `vehicle_id` | `Nr. inmatriculare`, `Mijloc transport`, `NR_AUTO` (pseudonymised) |

## deposits (warehouses) [D6]

Output: `deposits.parquet` (GeoParquet, one file), sorted by `deposit_id`.

| Column | Type | Null | Notes / validation |
|---|---|---|---|
| `deposit_id` | VARCHAR | no | reject if empty |
| `name` | VARCHAR | yes | |
| `lon` | DOUBLE | no | reject if missing / out of range |
| `lat` | DOUBLE | no | reject if missing / out of range |
| `footprint` | GEOMETRY (POLYGON, EPSG:4326) | yes | CSV holds WKT; invalid WKT -> NULL |
| `registered` | BOOLEAN | no | `true/false/1/0/yes/no`; anything else rejects the row |
| `source` | VARCHAR | no | default `flypix` when empty |
| `confidence` | DOUBLE | yes | 0-1; outside the range -> NULL |
| `geom` | GEOMETRY (POINT, EPSG:4326) | no | derived from `lon`,`lat` |

## vehicles [D8]

Output: `vehicles.parquet`, sorted by `vehicle_id`. (Plates are not pseudonymised: synthetic registry.)

| Column | Type | Null | Notes / validation |
|---|---|---|---|
| `vehicle_id` | VARCHAR | no | reject if empty |
| `plate` | VARCHAR | no | reject if empty |
| `class` | VARCHAR | no | `log_truck`, `trailer`, `van`, `other` (case-insensitive); else reject |
| `capacity_m3` | DOUBLE | yes | negative value rejects the row |
| `country` | VARCHAR | yes | |

## borders [D7]

Output: `borders.parquet` (GeoParquet, one file). National boundary from OSM / Geofabrik (Romania `admin_level=2`), loaded once per AOI; no CSV ingest yet (the simulator writes it, `pipeline/simulated.py`). Used for border-crossing detection (P4.2).

| Column | Type | Null | Notes |
|---|---|---|---|
| `border_id` | VARCHAR | no | e.g. `RO` |
| `name` | VARCHAR | yes | e.g. `Romania` |
| `geom` | GEOMETRY (POLYGON / MULTIPOLYGON, or (MULTI)LINESTRING), EPSG:4326 | no | a polygon is the **country area**: its boundary is the border line and it tells exit from enter; a line is the border line only (no direction) |

Simulation: one crude polygon whose northern edge follows the Maramures / Ukraine border at lat ~47.955-47.99 (lon 22.9-25.5).

## border_crossings [D7]

Output: `border_crossings.parquet` (GeoParquet, one file), road border crossings (OSM `barrier=border_control` on roads).

| Column | Type | Null | Notes |
|---|---|---|---|
| `crossing_id` | VARCHAR | no | e.g. `C-01` |
| `name` | VARCHAR | yes | e.g. `Sighetu Marmatiei - Solotvyno` |
| `lon` | DOUBLE | no | WGS84, used by the bbox prefilter |
| `lat` | DOUBLE | no | WGS84 |
| `geom` | GEOMETRY (POINT, EPSG:4326) | no | derived from `lon`,`lat` |

---

## DuckDB views and lookup helpers (`store/duck.py`)

`connect(data_dir) -> duckdb.DuckDBPyConnection` — in-memory connection, `spatial` loaded, `TimeZone=UTC`, and one read-only view per table over `<data_dir>/curated/` (Hive partitioning on for tachograph/toll). A view whose files do not exist is skipped with a log warning; the helpers then raise `LookupError`.

| View | Source | Spec |
|---|---|---|
| `tachograph` | `tachograph/day=*/*.parquet` (+ `day`) | D3 |
| `toll` | `toll/day=*/*.parquet` (+ `day`) | D4 |
| `sumal_permits` | `sumal_permits.parquet` | D5 |
| `deposits` | `deposits.parquet` | D6 |
| `vehicles` | `vehicles.parquet` | D8 |
| `borders` | `borders.parquet` | D7 |
| `border_crossings` | `border_crossings.parquet` | D7 |

**Argument conventions.** `geom`: any shapely geometry in WGS84 lon/lat (point, polygon, ...). `bbox`: `(minlon, minlat, maxlon, maxlat)` in WGS84. `radius_m` and all `distance_m` values are metres, computed in EPSG:3035 (ETRS89-LAEA). `t_from`/`t_to`: `datetime`, **inclusive**; naive = UTC, timezone-aware values are converted to UTC. Every helper returns a `pyarrow.Table` (`.to_pylist()`, `.to_pandas()`, `.column(name)`); empty results have the same columns and zero rows. Spatial helpers do a cheap `lon/lat BETWEEN` prefilter, then `ST_Distance` on survivors.

| Helper | Returns (columns, in order) | Order |
|---|---|---|
| `permits_near(con, geom, radius_m, t_from, t_to)` — permits with `emitted_at` in the window whose point is within `radius_m` of `geom` | `permit_id, emitted_at, lon, lat, volume_m3, species, holder, vehicle_id, distance_m` | `distance_m, permit_id` |
| `tacho_points_in(con, bbox, t_from, t_to, vehicle_id=None)` — points in the box and window, optionally one vehicle | `vehicle_id, ts, lon, lat, speed_kmh, heading, driver_card_id, activity` | `vehicle_id, ts` |
| `toll_passages(con, vehicle_id, t_from, t_to)` | `vehicle_id, plate, gantry_id, gantry_lon, gantry_lat, ts, road, direction` | `ts` |
| `deposits_near(con, geom, radius_m)` — distance to the footprint polygon if present, else to the deposit point | `deposit_id, name, lon, lat, footprint_wkt, registered, source, confidence, distance_m` | `distance_m, deposit_id` |
| `vehicle_info(con, vehicle_ids)` — unknown ids are absent from the result | `vehicle_id, plate, class, capacity_m3, country` | `vehicle_id` |
| `border_crossings_near(con, geom, radius_m)` — road crossings within `radius_m` of `geom` | `crossing_id, name, lon, lat, distance_m` | `distance_m, crossing_id` |
| `border_geometry(con)` — every boundary row (no spatial filter: one country) | `border_id, name, geom_wkt` | `border_id` |

`permits_near` returns `distance_m = 0` for permits inside a polygon `geom`. `deposits_near` prefilters with a 500 m extra margin so large footprints whose centre point is outside the radius are not missed.

In the pipeline, `zone_lookup.StoreLookups` wraps these helpers; a missing view reads as empty (`border_crossings_near` -> `[]`, `border_geometry` -> `None`), so a run without D7 data simply has no border stops or border events.

---

## Run files written by stages 4-5 (`data/runs/{run_id}/`)

Written by `pipeline/zone_lookup.py` (stage 2-4 lookup) and `pipeline/s5_journey.py` (stage 5). Timestamps are naive UTC (`TIMESTAMP`), coordinates WGS84. Every traced vehicle route has `route_id = <vehicle_id>@<loading stop start>` and `hop` (0 = zone candidate, k = after k vehicle changes); `s3_candidates` (hop 0) and `s4_hops` (hop >= 1) share one schema (P3.7 columns + `route_id, hop, from_deposit_id, from_vehicle_id, deposits_before`). `s4_stops` rows add `route_id, hop, at_start, deposit_name, crossing_id, crossing_name, crossing_dist_m` and `kind` is `deposit | border | other` (P4.1). `s4_handoffs` rows add `to_stop_start, hop, from_route_id, to_route_id`. `s2_risk_zones` has a `permits` list (`permit_id, emitted_at, lon, lat, volume_m3`) next to `permit_ids`.

### s4_border_events [P4.2]

One row per point where a traced route crosses the border line.

| Column | Type | Notes | API (`schemas.py`) |
|---|---|---|---|
| `loss_id`, `route_id`, `vehicle_id`, `hop` | VARCHAR / INT | the route that crosses | `BorderEvent.vehicle_id` |
| `event_idx` | BIGINT | 0.. per route, in route order | |
| `ts` | TIMESTAMP | linear interpolation between the two tachograph points around the crossing | `BorderEvent.ts` |
| `lon`, `lat` | DOUBLE | crossing point | `BorderEvent.lon/lat` |
| `direction` | VARCHAR | `exit` / `enter` (country polygon), NULL for a line-only border | |
| `crossing_id`, `crossing_name`, `crossing_dist_m` | | nearest road crossing within `BORDER_NAME_SEARCH_M` (NULL if none) | `BorderEvent.name` = `crossing_name` |

### s5_journeys [P5.1-P5.4]

One row **per leg** of each of the top `TOP_N_JOURNEYS` journeys per case; journey-level columns are repeated on every leg. Group by `journey_id`, order by `leg_idx`.

| Column | Type | Notes | API |
|---|---|---|---|
| `case_id`, `loss_id` | VARCHAR | | `Journey.case_id` |
| `journey_id`, `journey_rank` | VARCHAR, BIGINT | `<case_id>-J<rank>`, rank 1 = best | |
| `journey_confidence` | DOUBLE | product of leg confidences | `Journey.confidence` |
| `n_legs`, `n_deposits`, `ends_at`, `end_node` | | `ends_at` = `border` or `deposit` | |
| `leg_idx` | BIGINT | 0.. within the journey | order of `Journey.legs` |
| `vehicle_id`, `route_id`, `hop` | | the vehicle driving the leg | `Leg.vehicle_id` |
| `from_node`, `to_node` | VARCHAR | `zone:<loss_id>`, `deposit:<deposit_id>`, `border:<crossing_id>` (`border:unnamed`) | `Leg.from_node/to_node` |
| `dep_ts`, `arr_ts` | TIMESTAMP | end of the stop left; arrival at the next node (deposit stop start, or border event time / border stop start) | `Leg.dep_ts/arr_ts` |
| `confidence` | DOUBLE | edge confidence (P5.3) | `Leg.confidence` |
| `stop_duration_score`, `toll_consistency`, `toll_score`, `handoff_score` | DOUBLE | P5.3 sub-scores (`toll_consistency` raw, may be NULL) | |
| `handoff` | STRUCT(deposit_id, from_vehicle, to_vehicle, ts, arrival_ts, delta_h, score), NULL | the hand-off the leg starts with; `ts` = departure of the next vehicle | `Journey.handoffs[]` = non-NULL `handoff` of the legs |
| `stops` | LIST(STRUCT(id, kind, name, lon, lat, arrival, departure, vehicle_id, deposit_id, deposit_registered, crossing_id, at_start)) | stops of this vehicle from the stop it leaves to the stop it arrives at | `Journey.stops[]` = concatenation over legs (`Stop` fields) |
| `border_events` | LIST(STRUCT(name, crossing_id, lon, lat, ts, vehicle_id, direction)) | border events in `[dep_ts, arr_ts]` | `Journey.border_events[]` = concatenation |
| `path` | LIST(STRUCT(lon, lat, ts)) | tachograph points in `[dep_ts, arr_ts]`, plus the crossing point when the leg ends at a border event | `Leg.path` (`TimedPoint`) |

### s5_cases [P5.4-P5.5]

One row per risk zone (also zones with no journey), sorted by `severity` desc, then `case_id`.

| Column | Type | Notes | API |
|---|---|---|---|
| `case_id` | VARCHAR | `CASE-<loss_id>` | `CaseSummary.id` |
| `loss_id`, `title` | VARCHAR | title names the journey end | `CaseSummary.title` |
| `classification` | VARCHAR | illegal / partial | `CaseSummary.classification` |
| `severity` | BIGINT | 0-100 | `CaseSummary.severity` |
| `area_ha` | DOUBLE | | `CaseSummary.area_ha` |
| `detected_at` | TIMESTAMP | = `t_after` (first image showing the cut) | `CaseSummary.detected_at` |
| `centroid_lon`, `centroid_lat` | DOUBLE | zone centroid | `CaseSummary.centroid` |
| `coverage`, `method`, `t_before`, `t_after` | | stage 1-2 fields | `CaseDetail.coverage/method` |
| `geom_wkt` | VARCHAR | zone polygon (WKT, WGS84) | `CaseDetail.zone` (GeoJSON Feature) |
| `permit_ids`, `permits` | LIST | `permits` = STRUCT(permit_id, emitted_at, lon, lat, volume_m3) | `CaseDetail.permits` |
| `n_candidates`, `n_vehicles`, `vehicle_ids` | | zone candidates + hand-off vehicles on the top journeys | `CaseSummary.vehicles` = `n_vehicles`; `Kpis.vehicles_involved` = distinct `vehicle_ids` over cases |
| `vehicles` | LIST(STRUCT(vehicle_id, plate, vehicle_class, toll_consistency, tamper_flag, role, hop, route_id)) | `role` = candidate / handoff; `toll_consistency` NULL when the vehicle had no toll passage | `CaseDetail.vehicle_list` |
| `n_journeys`, `best_journey_id`, `journey_confidence` | | best journey confidence, 0 when none | `CaseDetail.journey_confidence` |
| `border_crossed`, `n_border_crossings` | BOOLEAN, BIGINT | border nodes reached by the top journeys | `CaseSummary.border_crossed`; `Kpis.border_crossings` = sum |
| `tamper_flag` | BOOLEAN | any case vehicle has a tamper flag (P3.6) | `CaseSummary.tamper_flag` |
| `unregistered_deposit`, `deposit_ids` | | deposits on the top journeys | |
| `score_breakdown` | VARCHAR (JSON) | `{factor: points}` in the order of `[stage5.severity_weights]`; integer points that **sum to `severity`** | `CaseDetail.score_breakdown` |
| `score_factors` | VARCHAR (JSON) | `{factor: {value (0-1), weight}}`: the inputs behind each point value | |

`Kpis`: `illegal_ha` = sum of `area_ha` over cases with `classification = 'illegal'`, `open_cases` = row count, `vehicles_involved` = distinct `vehicle_ids`, `border_crossings` = sum of `n_border_crossings`.

"""Stage 5 - integrate, validate and export a versioned dataset [spec stages 11-13, section 7].

Output: ``60_datasets/<version>/``
- ``observations_all.parquet``  every observation, all columns (incl. leakage-prone ``X`` ones),
  per-task ``*_eligible`` / ``*_severity``;
- ``train_exploitation.parquet`` / ``train_transport.parquet``  eligible rows only, ``X`` columns
  and the other task's target removed, with ``target``, ``split`` and ``cv_fold``;
- ``schema.json`` (column roles), ``manifest.json`` (input hashes), ``validation_report.json``,
  ``DATACARD.md``.

The version id is ``cd-<hash of all inputs + config>``: unchanged inputs give the same id and the
existing directory is left untouched [R-VER-1].
"""

from __future__ import annotations

import csv
import hashlib
import json
import logging
from collections import Counter, defaultdict
from datetime import UTC, datetime

import pyarrow as pa
import pyarrow.parquet as pq

from forestguard.costdata.config import CODE_VERSION, REFERENCE_DIR, Config
from forestguard.costdata.dem import DemSource
from forestguard.costdata.io import fingerprint, write_parquet
from forestguard.costdata.stages.parcels import ACCEPTED
from forestguard.costdata.stages.terrain import TERRAIN_SCHEMA

log = logging.getLogger(__name__)
AGG_VERSION = "a1"

# Stored but never a feature (leakage) [spec 11.3]: totals are tariff x volume, the APV price is
# VMT minus the exploitation cost, components sum to the target.
X_COLUMNS = {
    "contract_value_total_ron",
    "deviz_total_lei",
    "deviz_direct_total_lei",
    "transport_total_lei",
    "exploit_cost_ron_m3_fisa",
    "apv_price_lei_m3",
    "cost_components_json",
}
TERRAIN_COLS = [f.name for f in TERRAIN_SCHEMA if f.type == pa.float32()]
TASKS = {
    "exploitation": ("exploit_cost_ron_m3", (1, 2000), (30, 400)),
    "transport": ("transport_cost_ron_m3", (0.5, 1000), (5, 200)),
}
# flag -> severity; per-task overrides are handled where the flag is created
EXCLUDE = {
    "missing_key",
    "unmatched",
    "partial_match",
    "match_suspect_only",
    "geom_invalid",
    "dem_insufficient",
    "dem_no_coverage",
    "value_out_of_range",
    "no_deflator",
    "cost_columns_confused",
    "no_geometry",
    "low_confidence",
}


def _rows(path):
    return pq.read_table(path).to_pylist() if path.exists() else []


def _price_index() -> dict[int, float]:
    with open(REFERENCE_DIR / "price_index.csv", encoding="utf-8") as f:
        return {
            int(r["year"]): float(r["index"])
            for r in csv.DictReader(f)
            if r.get("year") and r.get("index")
        }


def _stable_pct(salt: str, key: str) -> int:
    return int(hashlib.sha256(f"{salt}|{key}".encode()).hexdigest()[:8], 16) % 100


def _link_summary(links: list[dict], apv_area: float | None) -> dict:
    acc = [x for x in links if x["match_status"] in ACCEPTED]
    order = ["exact", "alias", "manual", "ua_relaxed", "fuzzy_accepted"]
    worst = (
        max((x["match_status"] for x in acc), key=order.index)
        if acc
        else ("not_found" if not links else sorted({x["match_status"] for x in links})[0])
    )
    area = sum(x["weight_area_ha"] or 0 for x in acc) or None
    if apv_area and area:
        frac = min(1.0, area / apv_area)
    else:
        frac = (len(acc) / len(links)) if links else 0.0
    gaps = [x["vintage_gap_years"] for x in acc if x["vintage_gap_years"] is not None]
    return {
        "n_ua_matched": len(acc),
        "matched_area_ha": area,
        "matched_area_fraction": frac,
        "match_status_overall": worst,
        "max_vintage_gap_years": max(gaps) if gaps else None,
        "match_reasons": sorted({x["match_reason"] or "" for x in links if x not in acc}),
    }


def run(cfg: Config, force: bool = False) -> dict:
    started = datetime.now(UTC)
    interim, feats = cfg.paths.interim, cfg.paths.features
    inputs = [
        interim / f
        for f in (
            "economic_observation.parquet",
            "obs_ua_link.parquet",
            "obs_geometry.parquet",
            "forest_unit.parquet",
        )
    ]
    inputs += [feats / "ua_terrain.parquet", *sorted(REFERENCE_DIR.glob("*.csv"))]
    fp = fingerprint(inputs, cfg.section_hash("dataset", "terrain", "dem"), AGG_VERSION)
    version = f"cd-{fp[:12]}"
    out = cfg.paths.datasets / version
    if out.exists() and not force:
        log.info("dataset %s exists, unchanged inputs", version)
        (cfg.paths.datasets / "LATEST").write_text(version, encoding="utf-8")
        return {"version": version, "path": str(out), "skipped": True}

    obs = _rows(interim / "economic_observation.parquet")
    links_by_obs: dict[str, list[dict]] = defaultdict(list)
    for x in _rows(interim / "obs_ua_link.parquet"):
        links_by_obs[x["obs_id"]].append(x)
    geom_by_obs = {g["obs_id"]: g for g in _rows(interim / "obs_geometry.parquet")}
    dem_version = DemSource(cfg.dem, cfg.paths.raw, offline=True).version
    tv = str(cfg.terrain["version"])
    terrain = {
        t["geom_hash"]: t
        for t in _rows(feats / "ua_terrain.parquet")
        if t["dem_version"] == dem_version and t["terrain_version"] == tv
    }
    pidx = _price_index()
    base_year = int(cfg.dataset["deflator_base_year"])
    min_conf = float(cfg.dataset["min_extraction_confidence"])
    salt, test_pct = str(cfg.dataset["split_salt"]), int(cfg.dataset["test_share_pct"])
    folds = int(cfg.dataset["cv_folds"])
    apv_counts = Counter((o["apv_key"], o["price_basis"]) for o in obs if o["apv_key"])

    rows: list[dict] = []
    for o in sorted(obs, key=lambda r: r["obs_id"]):
        flags = set(o["qa_flags"])
        ls = _link_summary(links_by_obs.get(o["obs_id"], []), o["apv_area_ha"])
        if ls["n_ua_matched"] == 0:
            flags.add("unmatched")
        elif ls["matched_area_fraction"] < 0.5:
            flags.add("partial_match")
        if ls["max_vintage_gap_years"] is not None and abs(ls["max_vintage_gap_years"]) > 10:
            flags.add("vintage_gap")
        g = geom_by_obs.get(o["obs_id"])
        t = terrain.get(g["geom_hash"]) if g else None
        if ls["n_ua_matched"] and g is None:
            flags.add("no_geometry")
        if g and t is None:
            flags.add("terrain_missing")
        if t:
            flags.update(t["terrain_flags"] or [])
        if not o["doc_id"] or not o["os_key"]:
            flags.add("missing_key")
        if o["extraction_confidence"] < min_conf and not o["manual_override"]:
            flags.add("low_confidence")
        if (o["apv_key"], o["price_basis"]) in apv_counts and apv_counts[
            (o["apv_key"], o["price_basis"])
        ] > 1:
            flags.add("dup_retender")
        if (
            o["exploit_cost_ron_m3_nominal"]
            and o["transport_cost_ron_m3_nominal"]
            and o["exploit_cost_ron_m3_nominal"] == o["transport_cost_ron_m3_nominal"]
        ):
            flags.add("cost_columns_confused")

        row = dict(o)
        row.pop("qa_flags")
        year = o["price_reference_year"]
        if not pidx:
            factor = None
            flags.add("not_deflated")
        elif year in pidx and base_year in pidx:
            factor = pidx[base_year] / pidx[year]
        else:
            factor = None
            flags.add("no_deflator")
        row["deflator_base_year"] = base_year
        row["deflator_factor"] = factor
        task_flags: dict[str, set[str]] = {}
        for task, (col, hard, soft) in TASKS.items():
            nominal = o[f"{col}_nominal"]
            real = nominal * factor if (nominal is not None and factor) else None
            row[f"{col}_real"] = real
            tf = set()
            # without any price index the nominal value is the target (flagged not_deflated)
            target = real if pidx else nominal
            if target is None:
                tf.add("no_target")
            elif not hard[0] <= target <= hard[1]:
                tf.add("value_out_of_range")
            elif not soft[0] <= target <= soft[1]:
                tf.add("value_unusual")
            row[f"target_{task}"] = target
            task_flags[task] = tf
        row.update(ls)
        row["match_reasons"] = "; ".join(r for r in ls["match_reasons"] if r) or None
        row["obs_geom_hash"] = g["geom_hash"] if g else None
        row["agg_area_ha"] = g["area_ha"] if g else None
        for c in TERRAIN_COLS:
            row[f"agg_{c}"] = t.get(c) if t else None
        row["dem_version"] = dem_version if t else None
        row["dem_surface_type"] = t["dem_surface_type"] if t else None
        row["terrain_version"] = tv if t else None
        row["aggregation_version"] = AGG_VERSION
        row["group_os"] = o["os_key"]
        pct = _stable_pct(salt, o["os_key"] or "")
        row["split"] = "test" if pct < test_pct else "train"
        row["cv_fold"] = (
            _stable_pct(salt + "|cv", o["os_key"] or "") % folds
            if row["split"] == "train"
            else None
        )
        row["sample_weight_dedup"] = 1.0 / apv_counts.get((o["apv_key"], o["price_basis"]), 1)
        for task in TASKS:
            # transport-only issues do not exclude exploitation rows and vice versa
            other = "transport" if task == "exploitation" else "exploitation"
            all_f = (flags - {f"no_target_{task}", f"no_target_{other}"}) | task_flags[task]
            sev = "exclude" if all_f & (EXCLUDE | {"no_target"}) else ("warn" if all_f else "ok")
            row[f"{task}_flags"] = sorted(all_f)
            row[f"{task}_severity"] = sev
            row[f"{task}_eligible"] = sev != "exclude"
        row["qa_flags"] = sorted(flags | task_flags["exploitation"] | task_flags["transport"])
        row["dataset_version"] = version
        rows.append(row)

    # --- write
    tmp = cfg.paths.datasets / f".{version}.tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    all_t = pa.Table.from_pylist(rows) if rows else pa.table({"obs_id": pa.array([], pa.string())})
    write_parquet(all_t, tmp / "observations_all.parquet", sort_by=["obs_id"])
    counts = {"observations_all": len(rows)}
    roles: dict[str, str] = {}
    for task, (col, _, _) in TASKS.items():
        other_col = TASKS["transport" if task == "exploitation" else "exploitation"][0]
        # own target goes to `target` / `target_nominal`; the other task's target never stays
        drop = X_COLUMNS | {
            c
            for c in all_t.column_names
            if c.startswith((other_col, col, "target_"))
            or (c.endswith(("_flags", "_severity", "_eligible")) and not c.startswith(task))
        }
        keep = [r for r in rows if r[f"{task}_eligible"]]
        trows = []
        for r in keep:
            d = {k: v for k, v in r.items() if k not in drop}
            d["target"] = r[f"target_{task}"]
            d["target_nominal"] = r[f"{col}_nominal"]
            d["train_eligible"] = True
            d["qa_severity"] = r[f"{task}_severity"]
            trows.append(d)
        tt = (
            pa.Table.from_pylist(trows, schema=_train_schema(all_t.schema, drop))
            if trows
            else pa.Table.from_pylist([], schema=_train_schema(all_t.schema, drop))
        )
        write_parquet(tt, tmp / f"train_{task}.parquet", sort_by=["obs_id"])
        counts[f"train_{task}"] = tt.num_rows
        assert not (set(tt.column_names) & X_COLUMNS), "VR-31 leakage column in training table"
    for c in all_t.column_names:
        roles[c] = (
            "X"
            if c in X_COLUMNS
            else "T"
            if c.startswith("target_") or c.endswith(("_nominal", "_real")) and "cost" in c
            else "F"
            if c.startswith(
                (
                    "agg_",
                    "share_",
                    "volume_",
                    "apv_area",
                    "harvest_year",
                    "extraction_distance",
                    "skidding",
                    "vmt_",
                    "dominant_species",
                    "ds_code",
                )
            )
            else "Q"
            if "flag" in c
            or c.endswith(("_eligible", "_severity"))
            or c.startswith(("match_", "n_ua", "matched_"))
            else "M"
        )
    report = {
        "version": version,
        "built_at": started.isoformat(),
        "counts": counts,
        "flags": dict(Counter(f for r in rows for f in r["qa_flags"])),
        "match_status": dict(Counter(r["match_status_overall"] for r in rows)),
        "per_ds": dict(Counter(r["ds_code"] or "?" for r in rows)),
        "eligible": {t: sum(r[f"{t}_eligible"] for r in rows) for t in TASKS},
        "exclusion_reasons": {
            t: dict(
                Counter(
                    f
                    for r in rows
                    if not r[f"{t}_eligible"]
                    for f in r[f"{t}_flags"]
                    if f in EXCLUDE or f == "no_target"
                )
            )
            for t in TASKS
        },
    }
    (tmp / "validation_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (tmp / "schema.json").write_text(
        json.dumps(
            [
                {"name": f.name, "type": str(f.type), "role": roles.get(f.name, "M")}
                for f in all_t.schema
            ],
            indent=2,
        ),
        encoding="utf-8",
    )
    (tmp / "manifest.json").write_text(
        json.dumps(
            {
                "version": version,
                "code_version": CODE_VERSION,
                "aggregation_version": AGG_VERSION,
                "dem_version": dem_version,
                "terrain_version": tv,
                "config": str(cfg.source),
                "config_hash": cfg.section_hash("dataset", "terrain", "dem"),
                "inputs": {p.name: (fingerprint([p]) if p.exists() else None) for p in inputs},
                "row_counts": counts,
                "built_at": started.isoformat(),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (tmp / "DATACARD.md").write_text(
        _datacard(version, report, dem_version, bool(pidx)), encoding="utf-8"
    )
    if out.exists():
        import shutil

        shutil.rmtree(out)
    tmp.rename(out)
    (cfg.paths.datasets / "LATEST").write_text(version, encoding="utf-8")
    return {"version": version, "path": str(out), **counts, "eligible": report["eligible"]}


def _train_schema(schema: pa.Schema, drop: set[str]) -> pa.Schema:
    fields = [f for f in schema if f.name not in drop]
    return pa.schema(
        [
            *fields,
            pa.field("target", pa.float64()),
            pa.field("target_nominal", pa.float64()),
            pa.field("train_eligible", pa.bool_()),
            pa.field("qa_severity", pa.string()),
        ]
    )


def _datacard(version: str, report: dict, dem_version: str, deflated: bool) -> str:
    deflation = (
        "deflated with price_index.csv"
        if deflated
        else "NOMINAL RON (price_index.csv empty; rows flagged not_deflated)"
    )
    return (
        f"""# Harvesting cost dataset {version}

Built {report["built_at"]} by `forestguard costdata build`. Spec: docs/COST_DATASET_SPEC.md.

## Contents
| Table | Rows |
|---|---|
"""
        + "\n".join(f"| `{k}.parquet` | {v} |" for k, v in report["counts"].items())
        + f"""

Eligible rows: {report["eligible"]}. Exclusion reasons: {report["exclusion_reasons"]}.

## Sources and licences
- Economic values: SEAP tender documents (caiet de sarcini: fișa de calcul, deviz), OCR-extracted.
  `price_basis = estimated_tariff` (authority estimate, not market price).
- Parcels: gis.mmap.ro `AS_privat_stat_2017_2026` (ArcGIS FeatureServer), cached per district.
- Terrain: {dem_version}. Copernicus DEM GLO-30 (c) DLR e.V. 2010-2014 and (c) Airbus 2014-2018,
  provided under COPERNICUS by the European Union and ESA. DSM: elevations include canopy.

## Known biases
- Targets are {deflation}.
- OCR: numbers repaired from letter confusions are flagged per cell (`parse_flags` upstream).
- Terrain is computed on the union of the matched UA polygons, not the exact cut area.
- No OpenStreetMap access features yet (spec stages 9-10).
"""
    )

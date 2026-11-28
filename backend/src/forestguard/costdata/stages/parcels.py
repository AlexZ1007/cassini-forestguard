"""Stage 3 - forest-unit geometries and observation -> UA matching [spec stages 4-6].

1. Resolve each referenced district (``ds_code`` + ``os_key``) against the layer's district list.
2. Download every resolved district once (cached) -> ``forest_unit.parquet`` (GeoParquet,
   EPSG:3844), one row per (district, UP, UA, ``an``); polygons sharing that key are dissolved.
3. Match each UA reference: ``exact`` -> ``ua_relaxed`` -> ``not_found`` (with reason).
4. ``manual_dir/parcel_locations.csv`` overrides: a lot listed there is linked to the given
   polygon (WKT, EPSG:4326) or to a point buffered by ``terrain.manual_point_radius_m``.
5. ``obs_geometry.parquet``: per observation, the union of its accepted UAs (terrain input).
"""

from __future__ import annotations

import csv
import logging
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import shapely
from rasterio.warp import transform_geom
from shapely import wkt as shapely_wkt
from shapely.geometry import MultiPolygon, Point, mapping, shape
from shapely.ops import unary_union

from forestguard.costdata import geo
from forestguard.costdata.arcgis import ArcGis, OfflineCacheMiss
from forestguard.costdata.config import REFERENCE_DIR, Config
from forestguard.costdata.io import (
    HttpError,
    geo_metadata,
    short_hash,
    write_manifest,
    write_parquet,
)
from forestguard.costdata.normalize import (
    codes_match,
    name_key,
    parse_up,
    similarity,
    sumal_code,
    ua_key,
    ua_parent,
)

log = logging.getLogger(__name__)
ACCEPTED = {"exact", "alias", "ua_relaxed", "fuzzy_accepted", "manual"}
MANUAL_HEADER = ["lot_code", "os", "up", "ua", "lat", "lon", "radius_m", "wkt", "note"]

UNIT_SCHEMA = pa.schema(
    [
        ("ua_uid", pa.string()),
        ("geom_hash", pa.string()),
        ("objectids", pa.list_(pa.int64())),
        ("directie", pa.string()),
        ("ocol", pa.string()),
        ("up", pa.string()),
        ("ua", pa.string()),
        ("ds_code", pa.string()),
        ("os_key", pa.string()),
        ("up_num", pa.int16()),
        ("ua_key", pa.string()),
        ("an", pa.int16()),
        ("spr_src", pa.float64()),
        ("shape_area_src", pa.float64()),
        ("shape_length_src", pa.float64()),
        ("area_ha", pa.float64()),
        ("perimeter_m", pa.float64()),
        ("compactness", pa.float32()),
        ("n_parts", pa.int16()),
        ("centroid_x", pa.float64()),
        ("centroid_y", pa.float64()),
        ("centroid_in_polygon", pa.bool_()),
        ("geom_valid_original", pa.bool_()),
        ("geom_repair", pa.string()),
        ("area_ratio_spr", pa.float32()),
        ("source", pa.string()),
        ("source_query_hash", pa.string()),
        ("geometry", pa.binary()),
    ]
)
LINK_SCHEMA = pa.schema(
    [
        ("obs_id", pa.string()),
        ("ref_idx", pa.int16()),
        ("ua_ref_raw", pa.string()),
        ("ua_uid", pa.string()),
        ("match_status", pa.string()),
        ("match_reason", pa.string()),
        ("match_score", pa.float32()),
        ("n_candidates", pa.int16()),
        ("vintage_gap_years", pa.int16()),
        ("ua_area_in_apv_ha", pa.float64()),
        ("weight_area_ha", pa.float64()),
        ("weight_source", pa.string()),
        ("weight_norm", pa.float64()),
    ]
)
DISTRICT_SCHEMA = pa.schema(
    [
        ("ds_code", pa.string()),
        ("os_key", pa.string()),
        ("layer_directie", pa.string()),
        ("layer_ocol", pa.string()),
        ("status", pa.string()),
        ("score", pa.float32()),
        ("n_features", pa.int32()),
        ("error", pa.string()),
    ]
)
OBS_GEOM_SCHEMA = pa.schema(
    [
        ("obs_id", pa.string()),
        ("geom_hash", pa.string()),
        ("n_units", pa.int16()),
        ("area_ha", pa.float64()),
        ("ua_uids", pa.list_(pa.string())),
        ("geometry", pa.binary()),
    ]
)


_TARGU = re.compile(r"\b(tg|tirgu|trg)\b")


def os_canon(key: str | None) -> str:
    """Spelling-independent district key: ``Tg_Lapus`` / ``Tirgu Lapus`` -> ``targu lapus``."""
    return _TARGU.sub("targu", key or "")


def load_os_aliases(path: Path = REFERENCE_DIR / "os_aliases.csv") -> dict[tuple[str, str], str]:
    """(ds_code, canonical raw key) -> ArcGIS ``ocol`` name."""
    if not path.exists():
        return {}
    with open(path, encoding="utf-8") as f:
        return {
            (r["ds_code"], os_canon(name_key(r["raw"]))): r["ocol"]
            for r in csv.DictReader(f)
            if r.get("raw") and r.get("ocol")
        }


def infer_ds_codes(
    os_keys: set[str], layer: list[tuple[str, str]], aliases: dict[tuple[str, str], str]
) -> dict[str, str]:
    """os_key -> directie for districts named without their directorate, when the name (or an
    alias) matches exactly one district of the whole layer."""
    by_name: dict[str, set[str]] = defaultdict(set)
    for d, o in layer:
        by_name[os_canon(name_key(o))].add(d)
    for d, raw in aliases:
        by_name[raw].add(d)
    out = {}
    for k in os_keys:
        ds = by_name.get(os_canon(k), set())
        if len(ds) == 1:
            out[k] = next(iter(ds))
    return out


def _resolve_districts(
    needed: set[tuple[str, str]],
    layer: list[tuple[str, str]],
    accept: float,
    review: float,
    aliases: dict[tuple[str, str], str] | None = None,
) -> dict[tuple[str, str], dict]:
    aliases = aliases or {}
    by_code: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for d, o in layer:
        by_code[d].append((os_canon(name_key(o)), o))
    out = {}
    for code, osk in sorted(needed):
        cands = by_code.get(code, [])
        ck = os_canon(osk)
        alias = aliases.get((code, ck))
        best = max(cands, key=lambda c: similarity(ck, c[0]), default=None)
        score = similarity(ck, best[0]) if best else 0.0
        if alias and any(o == alias for _, o in cands):
            best, score, status = (os_canon(name_key(alias)), alias), 1.0, "alias"
        elif best and best[0] == ck:
            status = "exact" if best[0] == osk else "alias"
        elif best and score >= accept:
            status = "fuzzy_accepted"
        elif best and score >= review:
            status = "fuzzy_review"
        else:
            status = "district_not_in_layer"
        out[(code, osk)] = {
            "ds_code": code,
            "os_key": osk,
            "layer_directie": code,
            "layer_ocol": best[1] if best and status != "district_not_in_layer" else None,
            "status": status,
            "score": round(score, 3),
            "n_features": None,
            "error": None,
        }
    return out


def _units_from_features(
    feats: list[dict], ds_code: str, os_key: str, qhash: str, work_crs: str
) -> list[dict]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for f in feats:
        p = f.get("properties") or {}
        up_num, _ = parse_up(None if p.get("up") is None else str(p.get("up")))
        groups[(up_num, ua_key(p.get("ua")), p.get("an"))].append(f)
    rows = []
    for (up_num, uk, an), fs in groups.items():
        parts, valid_all, repairs = [], True, set()
        for f in fs:
            g, valid, rep = geo.clean(f.get("geometry"))
            valid_all &= valid
            repairs.add(rep)
            if g is not None:
                parts.append(g)
        p0 = fs[0].get("properties") or {}
        g4326 = unary_union(parts) if parts else None
        g = geo.to_crs(g4326, "EPSG:4326", work_crs) if g4326 is not None else None
        repair = (
            "dissolved" if len(fs) > 1 else ("make_valid" if "make_valid" in repairs else "none")
        )
        m = geo.metrics(g) if g is not None else {}
        spr = sum((f["properties"].get("spr") or 0) for f in fs) or None
        rows.append(
            {
                "ua_uid": f"{ds_code}|{os_key}|{up_num}|{uk}|{an}",
                "geom_hash": geo.geom_hash(g) if g is not None else None,
                "objectids": sorted(int(f["properties"]["objectid"]) for f in fs),
                "directie": p0.get("directie"),
                "ocol": p0.get("ocol"),
                "up": None if p0.get("up") is None else str(p0.get("up")),
                "ua": p0.get("ua"),
                "ds_code": ds_code,
                "os_key": os_key,
                "up_num": up_num,
                "ua_key": uk,
                "an": an,
                "spr_src": spr,
                "shape_area_src": sum((f["properties"].get("SHAPE__Area") or 0) for f in fs)
                or None,
                "shape_length_src": sum((f["properties"].get("SHAPE__Length") or 0) for f in fs)
                or None,
                "area_ha": m.get("area_ha"),
                "perimeter_m": m.get("perimeter_m"),
                "compactness": m.get("compactness"),
                "n_parts": m.get("n_parts"),
                "centroid_x": m.get("centroid_x"),
                "centroid_y": m.get("centroid_y"),
                "centroid_in_polygon": m.get("centroid_in_polygon"),
                "geom_valid_original": valid_all,
                "geom_repair": repair,
                "area_ratio_spr": (m["area_ha"] / spr) if (m and spr) else None,
                "source": "arcgis",
                "source_query_hash": qhash,
                "geometry": shapely.to_wkb(g) if g is not None else None,
            }
        )
    return rows


def ensure_manual_template(manual_dir: Path) -> Path:
    path = manual_dir / "parcel_locations.csv"
    if not path.exists():
        manual_dir.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerow(MANUAL_HEADER)
    return path


def _manual_units(path: Path, radius_m: float, work_crs: str) -> list[dict]:
    out = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            r = {k: (v.strip() if v else None) for k, v in r.items()}
            if r.get("wkt"):
                g = geo.to_crs(shapely_wkt.loads(r["wkt"]), "EPSG:4326", work_crs)
                kind = "wkt"
            elif r.get("lat") and r.get("lon"):
                pt = shape(
                    transform_geom(
                        "EPSG:4326", work_crs, mapping(Point(float(r["lon"]), float(r["lat"])))
                    )
                )
                rad = float(r.get("radius_m") or radius_m)
                g = MultiPolygon([pt.buffer(rad, quad_segs=16)])
                kind = f"point_r{rad:g}"
            else:
                continue
            if g is None:
                continue
            m = geo.metrics(g)
            ghash = geo.geom_hash(g)
            out.append(
                {
                    "match": {
                        "lot_code": sumal_code(r.get("lot_code")),
                        "os_key": name_key(r.get("os")),
                        "up_num": parse_up(r.get("up"))[0],
                        "ua_key": ua_key(r.get("ua")),
                    },
                    "kind": kind,
                    "unit": {
                        "ua_uid": f"manual|{ghash[:16]}",
                        "geom_hash": ghash,
                        "objectids": [],
                        "directie": None,
                        "ocol": r.get("os"),
                        "up": r.get("up"),
                        "ua": r.get("ua"),
                        "ds_code": None,
                        "os_key": name_key(r.get("os")),
                        "up_num": parse_up(r.get("up"))[0],
                        "ua_key": ua_key(r.get("ua")),
                        "an": None,
                        "spr_src": None,
                        "shape_area_src": None,
                        "shape_length_src": None,
                        "area_ha": m["area_ha"],
                        "perimeter_m": m["perimeter_m"],
                        "compactness": m["compactness"],
                        "n_parts": m["n_parts"],
                        "centroid_x": m["centroid_x"],
                        "centroid_y": m["centroid_y"],
                        "centroid_in_polygon": m["centroid_in_polygon"],
                        "geom_valid_original": True,
                        "geom_repair": "none",
                        "area_ratio_spr": None,
                        "source": f"manual_{kind}",
                        "source_query_hash": None,
                        "geometry": shapely.to_wkb(g),
                    },
                }
            )
    return out


def _match_ref(
    ref: dict,
    units_by_key: dict,
    districts: dict,
    harvest_year: int | None,
) -> dict:
    base = {"ua_uid": None, "match_score": None, "n_candidates": 0, "vintage_gap_years": None}
    d = districts.get((ref["ds_code"], ref["os_key"]))
    if d is None or ref["ds_code"] is None:
        return {**base, "match_status": "not_found", "match_reason": "district_unknown"}
    if d["status"] in ("district_not_in_layer", "fetch_failed"):
        return {**base, "match_status": "not_found", "match_reason": d["status"]}
    dk = (ref["ds_code"], ref["os_key"])
    up, uk = ref["up_num"], ref["ua_key"]
    status, cands = "exact", units_by_key.get((*dk, up, uk), [])
    if not cands and uk:
        parent = ua_parent(uk)
        cands = units_by_key.get((*dk, up, parent), []) if parent else []
        if not cands:  # sub-index added when exactly one child exists ("45B" -> "45B1")
            kids = {
                k[3]
                for k in units_by_key
                if k[:3] == (*dk, up)
                and k[3]
                and k[3] != uk
                and k[3].startswith(uk)
                and ua_parent(k[3]) == uk
            }
            cands = units_by_key.get((*dk, up, kids.pop()), []) if len(kids) == 1 else []
        status = "ua_relaxed"
    if not cands:
        has_up = any(k[:3] == (*dk, up) for k in units_by_key)
        return {
            **base,
            "match_status": "not_found",
            "match_reason": "ua_not_found" if has_up else "up_not_found",
        }
    # one row per vintage: pick the vintage closest to the harvest year
    by_an = sorted(
        cands, key=lambda u: (abs((harvest_year or u["an"] or 0) - (u["an"] or 0)), -(u["an"] or 0))
    )
    best = by_an[0]
    if d["status"] == "fuzzy_review":
        status = "fuzzy_review"
    elif d["status"] in ("fuzzy_accepted", "alias") and status == "exact":
        status = d["status"]
    gap = (harvest_year - best["an"]) if (harvest_year and best["an"]) else None
    return {
        "ua_uid": best["ua_uid"],
        "match_status": status,
        "match_reason": f"district:{d['status']}; vintages:{len(cands)}",
        "match_score": d["score"],
        "n_candidates": len(cands),
        "vintage_gap_years": gap,
    }


def run(cfg: Config, force: bool = False, offline: bool = False) -> dict[str, int]:
    started = datetime.now(UTC)
    interim = cfg.paths.interim
    work_crs = cfg.dem["work_crs"]
    obs = pq.read_table(interim / "economic_observation.parquet").to_pylist()
    refs = pq.read_table(interim / "economic_observation_ua_refs.parquet").to_pylist()
    obs_by_id = {o["obs_id"]: o for o in obs}

    # 1-2. districts and geometries
    client = ArcGis(cfg.arcgis, cfg.paths.raw / "arcgis", offline=offline)
    aliases = load_os_aliases()
    try:
        layer = client.districts() if any(r["os_key"] for r in refs) else []
    except (HttpError, OfflineCacheMiss) as e:
        log.warning("district list unavailable: %s", e)
        layer = []
    # directorate missing in the document: take it from the district name when unambiguous
    inferred = infer_ds_codes(
        {r["os_key"] for r in refs if r["os_key"] and not r["ds_code"]}, layer, aliases
    )
    ds_inferred: set[tuple] = set()
    for r in refs:
        if not r["ds_code"] and r["os_key"] in inferred:
            r["ds_code"] = inferred[r["os_key"]]
            ds_inferred.add((r["obs_id"], r["ref_idx"]))
    needed = {(r["ds_code"], r["os_key"]) for r in refs if r["ds_code"] and r["os_key"]}
    districts = _resolve_districts(
        needed,
        layer,
        float(cfg.arcgis["fuzzy_accept"]),
        float(cfg.arcgis["fuzzy_review"]),
        aliases,
    )
    if needed and not layer:
        for d in districts.values():
            d["status"], d["error"] = "fetch_failed", "district list unavailable"
    units: list[dict] = []
    for d in districts.values():
        if d["status"] in ("district_not_in_layer", "fetch_failed"):
            continue
        try:
            feats, keys = client.district_features(d["layer_directie"], d["layer_ocol"])
        except (HttpError, OfflineCacheMiss) as e:
            d["status"], d["error"] = "fetch_failed", str(e)[:300]
            continue
        d["n_features"] = len(feats)
        units += _units_from_features(
            feats, d["ds_code"], d["os_key"], short_hash(*keys, n=16), work_crs
        )
    units_by_key: dict[tuple, list[dict]] = defaultdict(list)
    for u in units:
        units_by_key[(u["ds_code"], u["os_key"], u["up_num"], u["ua_key"])].append(u)

    # 3. matching
    links: list[dict] = []
    for r in refs:
        o = obs_by_id[r["obs_id"]]
        m = _match_ref(r, units_by_key, districts, o["harvest_year"])
        if (r["obs_id"], r["ref_idx"]) in ds_inferred:
            m["match_reason"] = f"{m['match_reason']}; ds_inferred_from_os"
        links.append(
            {
                "obs_id": r["obs_id"],
                "ref_idx": r["ref_idx"],
                "ua_ref_raw": r["ua_ref_raw"],
                "ua_area_in_apv_ha": r["ua_area_in_apv_ha"],
                **m,
            }
        )

    # 4. manual overrides
    manual_path = ensure_manual_template(cfg.paths.manual_dir)
    manual = _manual_units(manual_path, float(cfg.terrain["manual_point_radius_m"]), work_crs)
    for o in obs:
        hits = [
            m
            for m in manual
            if (
                m["match"]["lot_code"]
                and codes_match(m["match"]["lot_code"], o["lot_code"] or o["lot_code_deviz"])
            )
            or (
                not m["match"]["lot_code"]
                and m["match"]["os_key"] == o["os_key"]
                and m["match"]["ua_key"]
                and any(
                    r["obs_id"] == o["obs_id"]
                    and r["ua_key"] == m["match"]["ua_key"]
                    and r["up_num"] == m["match"]["up_num"]
                    for r in refs
                )
            )
        ]
        if not hits:
            continue
        links = [x for x in links if x["obs_id"] != o["obs_id"]]
        for i, h in enumerate(hits):
            units.append(h["unit"])
            links.append(
                {
                    "obs_id": o["obs_id"],
                    "ref_idx": i,
                    "ua_ref_raw": o["ua_refs_raw"] or "manual",
                    "ua_uid": h["unit"]["ua_uid"],
                    "match_status": "manual",
                    "match_reason": f"parcel_locations.csv:{h['kind']}",
                    "match_score": 1.0,
                    "n_candidates": 1,
                    "vintage_gap_years": None,
                    "ua_area_in_apv_ha": None,
                }
            )

    # plausibility [R-MATCH-7] and weights
    unit_by_uid = {u["ua_uid"]: u for u in units}
    for x in links:
        u = unit_by_uid.get(x["ua_uid"]) if x["ua_uid"] else None
        if (
            u
            and x["match_status"] in ("exact", "alias")
            and x["ua_area_in_apv_ha"]
            and u["area_ha"]
            and x["ua_area_in_apv_ha"] > 1.1 * u["area_ha"]
        ):
            x["match_status"], x["match_reason"] = "match_suspect", "area_apv_gt_ua"
        if x["ua_area_in_apv_ha"]:
            x["weight_area_ha"], x["weight_source"] = x["ua_area_in_apv_ha"], "apv_area"
        elif u and u["area_ha"]:
            x["weight_area_ha"], x["weight_source"] = u["area_ha"], "geometry_area"
        else:
            x["weight_area_ha"], x["weight_source"] = None, "equal"
    by_obs: dict[str, list[dict]] = defaultdict(list)
    for x in links:
        by_obs[x["obs_id"]].append(x)
    obs_geoms: list[dict] = []
    for oid, xs in by_obs.items():
        acc = [x for x in xs if x["match_status"] in ACCEPTED]
        tot = sum(x["weight_area_ha"] or 0 for x in acc)
        for x in xs:
            x["weight_norm"] = (
                ((x["weight_area_ha"] or 0) / tot if tot else (1 / len(acc) if acc else None))
                if x in acc
                else None
            )
        geoms = [
            shapely.from_wkb(unit_by_uid[x["ua_uid"]]["geometry"])
            for x in acc
            if unit_by_uid.get(x["ua_uid"], {}).get("geometry")
        ]
        if geoms:
            g = geo.polygonal(unary_union(geoms))
            obs_geoms.append(
                {
                    "obs_id": oid,
                    "geom_hash": geo.geom_hash(g),
                    "n_units": len(geoms),
                    "area_ha": g.area / 10_000,
                    "ua_uids": sorted(x["ua_uid"] for x in acc),
                    "geometry": shapely.to_wkb(g),
                }
            )

    # 5. write
    gmeta = geo_metadata(geo.crs_projjson(work_crs), ["MultiPolygon"])
    unit_rows = list({u["ua_uid"]: u for u in units}.values())
    write_parquet(
        pa.Table.from_pylist(unit_rows, schema=UNIT_SCHEMA),
        interim / "forest_unit.parquet",
        sort_by=["ua_uid"],
        metadata=gmeta,
    )
    write_parquet(
        pa.Table.from_pylist(links, schema=LINK_SCHEMA),
        interim / "obs_ua_link.parquet",
        sort_by=["obs_id", "ref_idx"],
    )
    write_parquet(
        pa.Table.from_pylist(list(districts.values()), schema=DISTRICT_SCHEMA),
        interim / "district_resolution.parquet",
        sort_by=["ds_code", "os_key"],
    )
    write_parquet(
        pa.Table.from_pylist(obs_geoms, schema=OBS_GEOM_SCHEMA),
        interim / "obs_geometry.parquet",
        sort_by=["obs_id"],
        metadata=gmeta,
    )
    review = [
        x
        for x in links
        if x["match_status"] in ("fuzzy_review", "ambiguous", "match_suspect", "not_found")
    ]
    with open(interim / "match_review.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["obs_id", "lot_code", "os", "ua_ref_raw", "match_status", "match_reason"])
        for x in review:
            o = obs_by_id[x["obs_id"]]
            w.writerow(
                [
                    x["obs_id"],
                    o["lot_code"] or o["lot_code_deviz"],
                    o["os_display"],
                    x["ua_ref_raw"],
                    x["match_status"],
                    x["match_reason"],
                ]
            )
    counts = {
        "forest_unit": len(unit_rows),
        "obs_ua_link": len(links),
        "obs_geometry": len(obs_geoms),
        "districts": len(districts),
        "to_review": len(review),
    }
    write_manifest(
        interim,
        "parcels",
        short_hash(started.isoformat()),
        counts,
        started,
        work_crs=work_crs,
        districts=list(districts.values()),
    )
    return counts

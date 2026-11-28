"""Stage 2 - normalize extracted cells into economic observations [spec stage 3, schema 5.3].

Grain: one harvesting lot (partida, keyed by its SUMAL APV number) of one document with one
price basis. SEAP tender documents carry the authority's estimate, so ``price_basis`` is
``estimated_tariff``.

Sources per lot:
- ``lots`` (fișa de calcul): UP/UA rows, volumes, VMT, APV price.
- ``deviz_lines`` (deviz de exploatare): operation lines and the final ``TOTAL IV`` (lei).
- ``assortments``: volume per species, for species shares.
- ``pages``: OCR text, for publication year and VAT statement.

Targets: ``exploit_cost_ron_m3_nominal = (TOTAL IV - transport lines) / net volume`` and
``transport_cost_ron_m3_nominal = transport lines / net volume`` (null when the deviz has no
transport operation). A second estimate, ``VMT - APV price``, is kept for cross-checking only.
"""

from __future__ import annotations

import csv
import json
import logging
import re
from collections import Counter, defaultdict
from datetime import UTC, datetime

import pyarrow as pa
import pyarrow.parquet as pq

from forestguard.costdata.config import REFERENCE_DIR, Config
from forestguard.costdata.io import (
    fingerprint,
    short_hash,
    up_to_date,
    write_manifest,
    write_parquet,
)
from forestguard.costdata.normalize import (
    codes_match,
    display_name,
    name_key,
    parse_range_m,
    parse_up,
    similarity,
    strip_diacritics,
    sumal_code,
    ua_key,
    year_from_sumal,
)

log = logging.getLogger(__name__)
NORMALIZER_VERSION = "n2"
SPECIES_GROUPS = ("resinous", "beech", "oak", "other_hardwood", "softwood_broadleaf")

OBS_SCHEMA = pa.schema(
    [
        ("obs_id", pa.string()),
        ("doc_id", pa.string()),
        ("source_file", pa.string()),
        ("lot_code", pa.string()),
        ("lot_code_deviz", pa.string()),
        ("apv_key", pa.string()),
        ("ds_raw", pa.string()),
        ("os_raw", pa.string()),
        ("ds_code", pa.string()),
        ("ds_key", pa.string()),
        ("os_key", pa.string()),
        ("os_display", pa.string()),
        ("ua_refs_raw", pa.string()),
        ("n_ua_refs", pa.int16()),
        ("harvest_year", pa.int16()),
        ("publication_year", pa.int16()),
        ("price_reference_year", pa.int16()),
        ("apv_area_ha", pa.float64()),
        ("volume_gross_m3", pa.float64()),
        ("volume_net_m3", pa.float64()),
        ("volume_basis", pa.string()),
        ("volume_per_ha_m3", pa.float64()),
        ("share_resinous", pa.float32()),
        ("share_beech", pa.float32()),
        ("share_oak", pa.float32()),
        ("share_other_hardwood", pa.float32()),
        ("share_softwood_broadleaf", pa.float32()),
        ("share_species_unknown", pa.float32()),
        ("dominant_species", pa.string()),
        ("extraction_distance_m", pa.float64()),
        ("skidding_distance_class_m", pa.float64()),
        ("price_basis", pa.string()),
        ("currency_original", pa.string()),
        ("vat_status", pa.string()),
        ("deviz_total_lei", pa.float64()),
        ("deviz_direct_total_lei", pa.float64()),
        ("transport_total_lei", pa.float64()),
        ("exploit_cost_ron_m3_nominal", pa.float64()),
        ("transport_cost_ron_m3_nominal", pa.float64()),
        ("exploit_cost_ron_m3_fisa", pa.float64()),
        ("cost_components_json", pa.string()),
        ("vmt_lei_m3", pa.float64()),
        ("apv_price_lei_m3", pa.float64()),
        ("contract_value_total_ron", pa.float64()),
        ("extraction_confidence", pa.float32()),
        ("source_extract_ids", pa.list_(pa.string())),
        ("source_pages", pa.list_(pa.int32())),
        ("manual_override", pa.bool_()),
        ("qa_flags", pa.list_(pa.string())),
        ("normalizer_version", pa.string()),
    ]
)

REFS_SCHEMA = pa.schema(
    [
        ("obs_id", pa.string()),
        ("ref_idx", pa.int16()),
        ("ua_ref_raw", pa.string()),
        ("ds_code", pa.string()),
        ("os_key", pa.string()),
        ("up_raw", pa.string()),
        ("ua_raw", pa.string()),
        ("up_num", pa.int16()),
        ("ua_key", pa.string()),
        ("ua_area_in_apv_ha", pa.float64()),
        ("ua_volume_m3", pa.float64()),
        ("ref_flags", pa.list_(pa.string())),
    ]
)


# --- reference lookups ---------------------------------------------------------------------------


def _load_ds_codes() -> dict[str, str]:
    out: dict[str, str] = {}
    with open(REFERENCE_DIR / "ds_codes.csv", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for n in [r["name"], *(r["aliases"] or "").split(";"), r["code"]]:
                if k := name_key(n):
                    out[k] = r["code"]
    return out


def resolve_ds_code(name: str | None, table: dict[str, str]) -> tuple[str | None, list[str]]:
    k = name_key(name)
    if not k:
        return None, ["missing_ds"]
    if k in table:
        return table[k], []
    best = max(table, key=lambda t: similarity(k, t))
    if similarity(k, best) >= 0.85:
        return table[best], ["ds_fuzzy"]
    return None, ["ds_unknown"]


def _load_species() -> dict[str, str]:
    with open(REFERENCE_DIR / "species_groups.csv", encoding="utf-8") as f:
        return {name_key(r["species"]): r["group"] for r in csv.DictReader(f)}


# --- helpers -------------------------------------------------------------------------------------


def _rows(path) -> list[dict]:
    return pq.read_table(path).to_pylist() if path.exists() else []


def _has_flag(row: dict, col: str, flag: str) -> bool:
    return f"{col}:{flag}" in (row.get("parse_flags") or [])


def _text(row: dict, *cols: str) -> str:
    return strip_diacritics(" ".join(str(row.get(c) or "") for c in cols)).upper()


_SECTION = re.compile(r"\b([A-F])\s*\.\s*PROCES")
_COMPONENT = re.compile(r"TOTAL\s*([A-E])\b")


def _deviz_summary(lines: list[dict]) -> dict:
    """Totals, transport lines and cost components from the lines of one deviz."""
    flags: list[str] = []
    total = direct = None
    components: dict[str, float] = {}
    transport = 0.0
    skid_classes: list[float] = []
    ids: list[str] = []
    repaired = False
    for r in lines:
        txt = _text(r, "indicativ_deviz", "denumirea_operatiei", "distanta", "um", "cant_raw")
        sec = _SECTION.search(_text(r, "categorie_lucrari"))
        val = r.get("total_lei")
        if "TOTAL" in txt and re.search(r"\bIV\b", txt) and val is not None:
            total = val
            ids.append(r["extract_id"])
            repaired |= _has_flag(r, "total_lei", "ocr_repaired")
        elif "A+B" in txt.replace(" ", "") and val is not None:
            direct = val
        elif r.get("row_type") == "subtotal" or txt.startswith("TOTAL") or " TOTAL" in txt:
            m = _COMPONENT.search(txt.replace("TOTALA", "TOTAL A"))
            if m and val is not None:
                components[m.group(1)] = val
        if r.get("row_type") == "operation":
            op = _text(r, "indicativ_deviz", "denumirea_operatiei")
            if sec and sec.group(1) == "E" and "TRANSPORT" in op and val is not None:
                transport += val
                ids.append(r["extract_id"])
            if (
                sec
                and sec.group(1) == "B"
                and (d := parse_range_m(f"{r.get('distanta') or ''} {r.get('um') or ''}"))
            ):
                if d > 100:  # short manual moves (<=100 m) are not the skidding distance
                    skid_classes.append(d)
    if total is None:
        cands = [
            r
            for r in lines
            if r.get("row_type") in ("summary", "subtotal") and r.get("total_lei") is not None
        ]
        if cands:
            best = max(cands, key=lambda r: r["total_lei"])
            total = best["total_lei"]
            ids.append(best["extract_id"])
            flags.append("deviz_total_fallback")
    if repaired:
        flags.append("deviz_total_ocr_repaired")
    net_cands = [
        r["cant"]
        for r in lines
        if r.get("row_type") == "operation"
        and r.get("cant") is not None
        and (r.get("um") or "").strip().endswith("mc")
        and (s := _SECTION.search(_text(r, "categorie_lucrari")))
        and s.group(1) == "B"
    ]
    return {
        "total": total,
        "direct": direct,
        "components": components,
        "transport": transport if transport else None,
        "skid": max(skid_classes) if skid_classes else None,
        # most frequent quantity of the collection lines = the collected (net) volume
        "collected_m3": max(set(net_cands), key=lambda v: (net_cands.count(v), v))
        if net_cands
        else None,
        "ids": ids,
        "flags": flags,
        "pages": sorted({r["page_num"] for r in lines if r.get("page_num") is not None}),
    }


def _page_context(pages: list[dict]) -> tuple[dict[tuple, dict], dict[str, dict]]:
    """DS/OS named in the OCR page header: per (doc_id, page_num) and per document (the most
    frequent value, used only when it covers at least half of the pages that name one)."""
    per_page: dict[tuple, dict] = {}
    counts: dict[str, dict[str, Counter]] = defaultdict(lambda: {"ds": Counter(), "os": Counter()})
    for p in pages:
        ds, os_ = p.get("directia_silvica"), p.get("ocolul_silvic")
        per_page[(p.get("doc_id"), p.get("page_num"))] = {"ds": ds, "os": os_}
        if ds:
            counts[p.get("doc_id") or ""]["ds"][ds] += 1
        if os_:
            counts[p.get("doc_id") or ""]["os"][os_] += 1
    per_doc: dict[str, dict] = {}
    for doc, c in counts.items():
        d: dict[str, str | None] = {}
        for k, ctr in c.items():
            top = ctr.most_common(1)
            d[k] = top[0][0] if top and top[0][1] * 2 >= sum(ctr.values()) else None
        per_doc[doc] = d
    return per_page, per_doc


def _catalog_index(rows: list[dict]) -> dict[str, list[dict]]:
    """Lot catalogue rows (Anexa 1) by SUMAL code; total rows dropped."""
    out: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if str(r.get("is_total_row") or "").lower() == "true":
            continue
        if code := sumal_code(r.get("nr_sumal")):
            out[code].append(r)
    return out


def _catalog_rows(index: dict[str, list[dict]], code: str | None) -> list[dict]:
    if not code:
        return []
    if code in index:
        return index[code]
    return next((v for k, v in index.items() if codes_match(k, code)), [])


def _doc_info(pages: list[dict]) -> dict[str, dict]:
    """Per doc: publication year and VAT status from OCR text."""
    out: dict[str, dict] = {}
    for p in pages:
        d = out.setdefault(p["doc_id"] or "", {"years": [], "vat": None})
        if p.get("data_doc") and (m := re.search(r"(20\d{2})", p["data_doc"])):
            d["years"].append(int(m.group(1)))
        text = strip_diacritics(p.get("full_text") or "").lower()
        d["years"] += [int(y) for y in re.findall(r"\.\s?\d{2}\.(20\d{2})\b", text)]
        if re.search(r"fara\s*(tva|t\.?\s?v\.?\s?a|wa)\b", text):
            d["vat"] = "excl"
        elif d["vat"] is None and re.search(r"(cu|inclusiv)\s*tva\b", text):
            d["vat"] = "incl"
    return out


def _species(assort: list[dict], groups: dict[str, str]) -> tuple[dict, list[str]]:
    vol: dict[str, float] = defaultdict(float)
    by_species: dict[str, float] = defaultdict(float)
    for r in assort:
        v = r.get("volum_brut_mc")
        if v is None or "pierder" in (r.get("sortiment") or "").lower():
            continue
        sp = r.get("specia")
        g = groups.get(name_key(sp) or "", "unknown")
        vol[g] += v
        if sp:
            by_species[display_name(sp)] += v
    total = sum(vol.values())
    if total <= 0:
        return {}, ["no_species"]
    shares = {g: vol.get(g, 0.0) / total for g in SPECIES_GROUPS}
    shares["unknown"] = vol.get("unknown", 0.0) / total
    shares["dominant"] = max(by_species, key=by_species.get) if by_species else None
    return shares, (["species_partial"] if shares["unknown"] > 0.05 else [])


def _close(a: float | None, b: float | None, tol: float = 0.01) -> bool:
    return a is not None and b is not None and b != 0 and abs(a - b) / abs(b) <= tol


# --- stage ---------------------------------------------------------------------------------------


def run(cfg: Config, force: bool = False) -> dict[str, int]:
    started = datetime.now(UTC)
    src = cfg.paths.extracted
    inputs = [
        src / f"{k}.parquet" for k in ("lots", "deviz_lines", "assortments", "pages", "catalog")
    ]
    inputs += sorted(REFERENCE_DIR.glob("*.csv"))
    out_dir = cfg.paths.interim
    fp = fingerprint(inputs, cfg.section_hash("dataset"), NORMALIZER_VERSION)
    outs = [
        out_dir / "economic_observation.parquet",
        out_dir / "economic_observation_ua_refs.parquet",
    ]
    if not force and up_to_date(out_dir, "observations", fp, outs):
        log.info("observations: up to date")
        return {}

    lots = _rows(src / "lots.parquet")
    deviz = _rows(src / "deviz_lines.parquet")
    assort = _rows(src / "assortments.parquet")
    pages = _rows(src / "pages.parquet")
    docs = _doc_info(pages)
    page_ctx, doc_ctx = _page_context(pages)
    catalog = _catalog_index(_rows(src / "catalog.parquet"))
    ds_table, species = _load_ds_codes(), _load_species()
    tol = float(cfg.dataset["cost_crosscheck_tolerance"])

    # group sources by (doc, district key, lot code)
    def gkey(r: dict, code_col: str, alt_col: str, os_col: str = "ocolul_silvic") -> tuple:
        code = sumal_code(r.get(code_col)) or sumal_code(r.get(alt_col)) or (r.get(alt_col) or "")
        return (r.get("doc_id") or r.get("source_file"), name_key(r.get(os_col)) or "", code)

    lot_groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in lots:
        lot_groups[gkey(r, "partida_sumal", "partida_ff")].append(r)
    deviz_groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in deviz:
        deviz_groups[gkey(r, "nr_sumal", "partida")].append(r)
    assort_groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in assort:
        assort_groups[gkey(r, "partida_sumal", "partida_ff")].append(r)

    def find(groups: dict[tuple, list[dict]], key: tuple) -> tuple[tuple | None, list[dict]]:
        if key in groups:
            return key, groups[key]
        for k, v in groups.items():
            if k[0] == key[0] and k[1] == key[1] and codes_match(k[2], key[2]):
                return k, v
        return None, []

    obs_rows: list[dict] = []
    ref_rows: list[dict] = []
    used_deviz: set[tuple] = set()
    keys = list(lot_groups) + [k for k in deviz_groups]  # deviz-only lots appended below
    seen: set[tuple] = set()
    for key in keys:
        if key in seen or key in used_deviz:
            continue
        seen.add(key)
        lrows = lot_groups.get(key, [])
        if lrows:
            dkey, drows = find(deviz_groups, key)
        else:
            dkey, drows = key, deviz_groups[key]
        if dkey:
            used_deviz.add(dkey)
        _, arows = find(assort_groups, key)
        anyrow = (lrows or drows)[0]
        flags: list[str] = []
        conf = 1.0
        if any("doc_not_in_index" in (r.get("parse_flags") or []) for r in lrows + drows):
            flags.append("doc_not_in_index")

        doc_id = anyrow.get("doc_id")
        code = key[2] or None
        dcode = dkey[2] if dkey else None
        ds_raw = next(
            (r.get("directia_silvica") for r in lrows + drows if r.get("directia_silvica")), None
        )
        os_raw = next(
            (r.get("ocolul_silvic") for r in lrows + drows if r.get("ocolul_silvic")), None
        )
        # fall back to the OCR page header of the same page, then to the document
        src_pages = [(r.get("doc_id"), r.get("page_num")) for r in lrows + drows]
        if not ds_raw:
            ds_raw = next(
                (page_ctx[p]["ds"] for p in src_pages if page_ctx.get(p, {}).get("ds")), None
            ) or doc_ctx.get(doc_id, {}).get("ds")
            if ds_raw:
                flags.append("ds_from_page")
        if not os_raw:
            os_raw = next(
                (page_ctx[p]["os"] for p in src_pages if page_ctx.get(p, {}).get("os")), None
            ) or doc_ctx.get(doc_id, {}).get("os")
            if os_raw:
                flags.append("os_from_page")
        cat_rows = _catalog_rows(catalog, code) or _catalog_rows(catalog, dcode)
        if not os_raw and cat_rows:
            os_raw = next((r["ocolul_silvic"] for r in cat_rows if r.get("ocolul_silvic")), None)
            if os_raw:
                flags.append("os_from_catalog")
        ds_code, fl = resolve_ds_code(ds_raw, ds_table)
        flags += fl
        os_key = name_key(os_raw)
        if not os_key:
            flags.append("missing_key")

        # --- volumes
        gross = max(
            (r["total_volum_partida_mc"] for r in lrows if r.get("total_volum_partida_mc")),
            default=None,
        )
        if gross is None:
            s = sum(r["volum_brut_mc"] for r in lrows if r.get("volum_brut_mc"))
            gross = s or None
        vmt = next((r["vmt_lei_mc"] for r in lrows if r.get("vmt_lei_mc")), None)
        tvm = next(
            (r["total_valoare_minima_lei"] for r in lrows if r.get("total_valoare_minima_lei")),
            None,
        )
        apv_price = next((r["pret_apv_lei_mc"] for r in lrows if r.get("pret_apv_lei_mc")), None)
        net, basis = None, None
        if vmt and tvm:
            net, basis = round(tvm / vmt, 3), "fisa_value_over_vmt"
        fisa_net = net
        dsum = _deviz_summary(drows) if drows else None
        if dsum and dsum["collected_m3"]:
            if net is None:
                net, basis = dsum["collected_m3"], "deviz_collected"
            elif not _close(net, dsum["collected_m3"], 0.02):
                flags.append("net_volume_disagrees")
        if net is None and gross is not None:
            net, basis = gross, "gross"
            flags.append("volume_net_from_gross")
            conf -= 0.1
        if gross is None and net is None:
            flags.append("no_volume")

        area = sum(r["suprafata_ha"] for r in lrows if r.get("suprafata_ha")) or None
        dist = next(
            (
                r["distanta_medie_apropiat"]
                for r in lrows
                if r.get("distanta_medie_apropiat") is not None
            ),
            None,
        )
        if dist is not None and (
            any(_close(dist, v) for v in (gross, net, fisa_net)) or dist > 10_000
        ):
            flags.append("extraction_distance_suspect")  # OCR column shift (value is a volume)
            dist = None

        # --- costs
        total = dsum["total"] if dsum else None
        transport = dsum["transport"] if dsum else None
        exploit = transport_cost = None
        if total is not None and net:
            exploit = (total - (transport or 0.0)) / net
            transport_cost = transport / net if transport else None
        elif dsum is None:
            flags.append("no_deviz")
        if exploit is None:
            flags.append("no_target_exploitation")
        if transport_cost is None:
            flags.append("no_target_transport")
        fisa_cost = (vmt - apv_price) if (vmt and apv_price) else None
        if exploit and fisa_cost and abs(exploit - fisa_cost) / fisa_cost > tol:
            flags.append("value_inconsistent")
            conf -= 0.2
        if dsum:
            flags += dsum["flags"]
            conf -= 0.2 * ("deviz_total_fallback" in dsum["flags"])
            conf -= 0.15 * ("deviz_total_ocr_repaired" in dsum["flags"])

        # --- time, VAT
        harvest_year = year_from_sumal(code) or year_from_sumal(dcode)
        if harvest_year:
            flags.append("harvest_year_from_apv_code")
        info = docs.get(doc_id or "", {"years": [], "vat": None})
        pub_year = max(info["years"]) if info["years"] else None
        ref_year = pub_year or harvest_year
        if pub_year is None:
            flags.append("price_date_inferred")
        vat = info["vat"] or "unknown"
        if vat == "unknown":
            flags.append("vat_unknown")

        sp, fl = _species(arows, species)
        flags += fl

        # --- UA references
        obs_id = short_hash(doc_id, code or dcode, "estimated_tariff", n=20)
        refs: list[str] = []
        ref_src = lrows
        # the calculation sheet rarely carries a readable UP; the lot catalogue does
        if not any(parse_up(r.get("up"))[0] for r in lrows) and any(
            parse_up(r.get("up"))[0] and ua_key(r.get("ua")) for r in cat_rows
        ):
            ref_src = [r for r in cat_rows if parse_up(r.get("up"))[0] and ua_key(r.get("ua"))]
            flags.append("ua_refs_from_catalog")
        for i, r in enumerate(ref_src):
            up_num, upfl = parse_up(r.get("up"))
            uk = ua_key(r.get("ua"))
            if r.get("up") is None and r.get("ua") is None:
                continue
            raw = f"UP {r.get('up') or '?'} UA {r.get('ua') or '?'}"
            refs.append(raw)
            ref_rows.append(
                {
                    "obs_id": obs_id,
                    "ref_idx": i,
                    "ua_ref_raw": raw,
                    "ds_code": ds_code,
                    "os_key": os_key,
                    "up_raw": r.get("up"),
                    "ua_raw": r.get("ua"),
                    "up_num": up_num,
                    "ua_key": uk,
                    "ua_area_in_apv_ha": r.get("suprafata_ha"),
                    "ua_volume_m3": r.get("volum_brut_mc", r.get("volum_total_brut_mc")),
                    "ref_flags": upfl,
                }
            )
        if not refs:
            flags.append("no_ua_refs")

        used_cells = [r for r in lrows] + (
            [r for r in drows if r["extract_id"] in dsum["ids"]] if dsum else []
        )
        if any(
            "ocr_repaired" in f
            for r in lrows
            for f in (r.get("parse_flags") or [])
            if f.split(":")[0]
            in ("vmt_lei_mc", "total_valoare_minima_lei", "total_volum_partida_mc")
        ):
            conf -= 0.15
        pages = sorted({r["page_num"] for r in lrows + drows if r.get("page_num") is not None})
        obs_rows.append(
            {
                "obs_id": obs_id,
                "doc_id": doc_id,
                "source_file": anyrow.get("source_file"),
                "lot_code": code,
                "lot_code_deviz": dcode,
                "apv_key": f"{os_key}|{code or dcode}|{harvest_year}" if os_key else None,
                "ds_raw": ds_raw,
                "os_raw": os_raw,
                "ds_code": ds_code,
                "ds_key": name_key(ds_raw),
                "os_key": os_key,
                "os_display": display_name(os_raw),
                "ua_refs_raw": "; ".join(refs) or None,
                "n_ua_refs": len(refs),
                "harvest_year": harvest_year,
                "publication_year": pub_year,
                "price_reference_year": ref_year,
                "apv_area_ha": area,
                "volume_gross_m3": gross,
                "volume_net_m3": net,
                "volume_basis": basis,
                "volume_per_ha_m3": (gross / area) if (gross and area) else None,
                "share_resinous": sp.get("resinous"),
                "share_beech": sp.get("beech"),
                "share_oak": sp.get("oak"),
                "share_other_hardwood": sp.get("other_hardwood"),
                "share_softwood_broadleaf": sp.get("softwood_broadleaf"),
                "share_species_unknown": sp.get("unknown"),
                "dominant_species": sp.get("dominant"),
                "extraction_distance_m": dist,
                "skidding_distance_class_m": dsum["skid"] if dsum else None,
                "price_basis": "estimated_tariff",
                "currency_original": "RON",
                "vat_status": vat,
                "deviz_total_lei": total,
                "deviz_direct_total_lei": dsum["direct"] if dsum else None,
                "transport_total_lei": transport,
                "exploit_cost_ron_m3_nominal": round(exploit, 4) if exploit else None,
                "transport_cost_ron_m3_nominal": round(transport_cost, 4)
                if transport_cost
                else None,
                "exploit_cost_ron_m3_fisa": round(fisa_cost, 4) if fisa_cost else None,
                "cost_components_json": json.dumps(dsum["components"], sort_keys=True)
                if dsum and dsum["components"]
                else None,
                "vmt_lei_m3": vmt,
                "apv_price_lei_m3": apv_price,
                "contract_value_total_ron": total,
                "extraction_confidence": max(0.0, round(conf, 3)),
                "source_extract_ids": sorted({r["extract_id"] for r in used_cells}),
                "source_pages": pages,
                "manual_override": False,
                "qa_flags": sorted(set(flags)),
                "normalizer_version": NORMALIZER_VERSION,
            }
        )

    obs = pa.Table.from_pylist(obs_rows, schema=OBS_SCHEMA)
    refs = pa.Table.from_pylist(ref_rows, schema=REFS_SCHEMA)
    write_parquet(obs, outs[0], sort_by=["obs_id"])
    write_parquet(refs, outs[1], sort_by=["obs_id", "ref_idx"])
    counts = {"economic_observation": obs.num_rows, "ua_refs": refs.num_rows}
    write_manifest(out_dir, "observations", fp, counts, started)
    return counts

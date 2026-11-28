"""Stage 1 - ingest the extractor CSVs into typed, traceable Parquet [spec stage 1-2].

Input: ``<csv_dir>/seap_*.csv`` as written by the SEAP document extractor (OCR). Several files
per kind are allowed (``seap_devize_operatii_2.csv`` …), so new batches can be dropped next to the
old ones. Output: ``20_extracted/<kind>.parquet`` with every source column kept verbatim as
``<col>_raw`` (numeric columns) or ``<col>`` (text), the parsed number as ``<col>`` (float64,
null when unreadable) and ``parse_flags`` (``"<col>:<flag>"``).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa

from forestguard.costdata.config import Config
from forestguard.costdata.io import (
    fingerprint,
    read_csv_rows,
    short_hash,
    up_to_date,
    write_manifest,
    write_parquet,
)
from forestguard.costdata.normalize import parse_number

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Kind:
    pattern: str
    numeric: tuple[str, ...]
    integer: tuple[str, ...] = ()  # numeric columns cast to int64 (page numbers, counts)


KINDS: dict[str, Kind] = {
    "documents": Kind(
        "seap_fisiere_index*.csv", ("size_bytes", "page_count"), ("size_bytes", "page_count")
    ),
    "pages": Kind(
        "seap_pagini_ocr*.csv",
        ("page_num", "total_pages", "orientation_deg"),
        ("page_num", "total_pages", "orientation_deg"),
    ),
    "lots": Kind(
        "seap_fise_calcul_partizi*.csv",
        (
            "page_num",
            "suprafata_ha",
            "volum_brut_mc",
            "volum_brut_comerciabil_mc",
            "distanta_medie_apropiat",
            "pct_ll",
            "pret_referinta_apv_total_lei",
            "total_volum_partida_mc",
            "total_valoare_minima_lei",
            "vmt_lei_mc",
            "pret_unitar_maxim_executie_lei_mc",
            "cheltuieli_exploatare_unitare_lei_mc",
            "pret_apv_lei_mc",
            "profit_partida_lei_mc",
        ),
        ("page_num",),
    ),
    "assortments": Kind(
        "seap_fise_calcul_sortimente*.csv",
        ("page_num", "volum_brut_mc", "pret_unitar_lei_mc", "valoare_minima_lei"),
        ("page_num",),
    ),
    # lot catalogue (Anexa 1): the only table that reliably names UP + UA per lot
    "catalog": Kind(
        "seap_catalog_partizi*.csv",
        (
            "page_num",
            "suprafata_ha",
            "distanta_scos_apropiat_m",
            "volum_total_brut_mc",
            "pret_unitar_maxim_lei_mc",
            "valoare_exploatare_lei",
            "valoare_totala_lei",
        ),
        ("page_num",),
    ),
    "deviz_lines": Kind(
        "seap_devize_operatii*.csv",
        (
            "page_num",
            "cant",
            "procente",
            "nt",
            "ore",
            "pu",
            "manopera",
            "materiale_baza",
            "materiale_sporuri",
            "total_lei",
        ),
        ("page_num",),
    ),
}


def input_files(cfg: Config) -> dict[str, list[Path]]:
    return {k: sorted(cfg.paths.csv_dir.glob(v.pattern)) for k, v in KINDS.items()}


def _doc_index(files: list[Path], page_files: list[Path] = ()) -> dict[str, str]:
    """file name -> sha256 from the extractor's file index, completed from the OCR pages
    (``seap_pagini_ocr`` carries ``source_file`` + ``sha256`` per page, so a stale or partial
    file index does not cut lots/deviz rows off their document)."""
    out: dict[str, str] = {}
    for f in page_files:
        for r in read_csv_rows(f):
            if r.get("source_file") and r.get("sha256"):
                out.setdefault(r["source_file"], r["sha256"])
    for f in files:
        for r in read_csv_rows(f):
            if r.get("file_name") and r.get("sha256"):
                out[r["file_name"]] = r["sha256"]
    return out


def _table(kind: str, spec: Kind, files: list[Path], docs: dict[str, str]) -> pa.Table:
    rows: list[dict] = []
    for f in files:
        for i, r in enumerate(read_csv_rows(f), start=1):
            rows.append({"_src_csv": f.name, "_src_row": i, **r})
    cols: list[str] = []
    for r in rows:
        cols += [c for c in r if c not in cols]
    if not rows:  # keep the schema even when no file exists yet
        cols = ["_src_csv", "_src_row", *spec.numeric]

    out: dict[str, list] = {"extract_id": [], "doc_id": [], "src_csv": [], "src_row": []}
    text_cols = [c for c in cols if c not in spec.numeric and not c.startswith("_src")]
    for c in text_cols:
        out[c] = []
    for c in spec.numeric:
        out[c] = []
        out[c + "_raw"] = []
    out["parse_flags"] = []

    for r in rows:
        raw_payload = {c: r.get(c) for c in cols if not c.startswith("_src")}
        out["extract_id"].append(
            short_hash(kind, json.dumps(raw_payload, sort_keys=True), r["_src_row"], n=20)
        )
        name = r.get("source_file") or r.get("file_name") or ""
        doc_id = r.get("sha256") or docs.get(name)
        surrogate = doc_id is None and bool(name)
        if surrogate:  # file not in seap_fisiere_index: stable id from the file name
            doc_id = "name-" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:59]
        out["doc_id"].append(doc_id)
        out["src_csv"].append(r["_src_csv"])
        out["src_row"].append(r["_src_row"])
        for c in text_cols:
            out[c].append(r.get(c))
        flags: list[str] = []
        for c in spec.numeric:
            v, fl = parse_number(r.get(c))
            if c in spec.integer and v is not None:
                v = int(v)
            out[c].append(v)
            out[c + "_raw"].append(r.get(c))
            flags += [f"{c}:{x}" for x in fl]
        if surrogate:
            flags.append("doc_not_in_index")
        elif doc_id is None:
            flags.append("doc_id_unknown")
        out["parse_flags"].append(flags)

    fields = []
    for name, _vals in out.items():
        if name in spec.integer or name == "src_row":
            t = pa.int64()
        elif name in spec.numeric:
            t = pa.float64()
        elif name == "parse_flags":
            t = pa.list_(pa.string())
        else:
            t = pa.string()
        fields.append(pa.field(name, t))
    return pa.table(out, schema=pa.schema(fields))


def run(cfg: Config, force: bool = False) -> dict[str, int]:
    started = datetime.now(UTC)
    files = input_files(cfg)
    out_dir = cfg.paths.extracted
    all_files = [f for fs in files.values() for f in fs]
    fp = fingerprint(all_files)
    outputs = [out_dir / f"{k}.parquet" for k in KINDS]
    if not force and up_to_date(out_dir, "ingest", fp, outputs):
        log.info("ingest: up to date")
        return {}
    if not files["lots"] and not files["deviz_lines"]:
        raise FileNotFoundError(
            f"no seap_fise_calcul_partizi*/seap_devize_operatii* CSV in {cfg.paths.csv_dir}"
        )
    docs = _doc_index(files["documents"], files["pages"])
    counts: dict[str, int] = {}
    for kind, spec in KINDS.items():
        t = _table(kind, spec, files[kind], docs)
        write_parquet(t, out_dir / f"{kind}.parquet", sort_by=["src_csv", "src_row"])
        counts[kind] = t.num_rows
    write_manifest(
        out_dir,
        "ingest",
        fp,
        counts,
        started,
        inputs={k: [f.name for f in v] for k, v in files.items()},
    )
    return counts

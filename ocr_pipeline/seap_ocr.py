#!/usr/bin/env python3
"""SEAP tender scans -> ``seap_*.csv`` tables, read by a hosted vision model on OpenRouter.

Usage (from the repo root):

    python ocr_pipeline/seap_ocr.py <folder with SEAP PDFs> [--out ocr_pipeline/output]

The output folder gets the same CSV files (and the same columns) as the previous Tesseract
extractor, so the cost dataset pipeline reads it unchanged:

    forestguard costdata run --csv-dir <out> --force

Per page:
  1. render at ``--dpi`` (PyMuPDF), grayscale;
  2. local orientation fix (0/90 deg by text-line projection) and deskew (small tilt, +-8 deg);
  3. one vision-model call with a JSON schema: page type, header, full text and the rows of the
     table type found on the page (catalog / calculation sheet / assortments / deviz). Values are
     transcribed exactly as printed; nothing is computed by the model;
  4. if the model says the page is still rotated (e.g. upside down), rotate and read again;
  5. arithmetic checks on the rows (volume x price = value, SUMAL code format, ...); pages that
     fail are read again by ``--verify-model`` and the reading with fewer failures is kept.

Every model answer is cached in ``<out>/_cache`` (keyed by file hash, page, model and prompt
version), so an interrupted or repeated run costs nothing for pages already read.

Environment: ``OPENROUTER_API_KEY`` (or a ``.env`` file next to this script).
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import logging
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageOps

PROMPT_VERSION = "p1"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "google/gemini-3.8-flash"
DEFAULT_VERIFY_MODEL = "anthropic/claude-sonnet-5.5"
PDF_EXT = {".pdf"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}

log = logging.getLogger("seap_ocr")

# --- output tables (columns identical to the previous extractor) --------------------------------

COLUMNS: dict[str, list[str]] = {
    "seap_fisiere_index.csv": [
        "file_name", "sha256", "size_bytes", "is_duplicate", "duplicate_of", "page_count",
        "detected_types",
    ],
    "seap_pagini_ocr.csv": [
        "source_file", "sha256", "page_num", "total_pages", "doc_type", "orientation_deg",
        "directia_silvica", "ocolul_silvic", "nr_inregistrare", "data_doc", "partida_nr",
        "nr_sumal", "full_text",
    ],
    "seap_catalog_partizi.csv": [
        "source_file", "page_num", "doc_title", "nr_lot", "ocolul_silvic", "proprietar",
        "partida_nr_ocol", "nr_sumal", "denumire", "fel_taiere", "up", "ua", "suprafata_ha",
        "distanta_scos_apropiat_m", "volum_total_brut_mc", "pret_unitar_maxim_lei_mc",
        "valoare_exploatare_lei", "garantie_1pct_lei", "transport_volum_mc",
        "transport_distanta_medie", "transport_pret_unitar", "transport_valoare_lei",
        "valoare_totala_lei", "garantie_totala_1pct_lei", "observatii", "is_total_row",
    ],
    "seap_fise_calcul_partizi.csv": [
        "source_file", "page_num", "directia_silvica", "ocolul_silvic", "partida_sumal",
        "partida_ff", "up", "ua", "suprafata_ha", "volum_brut_mc", "volum_brut_comerciabil_mc",
        "distanta_medie_apropiat", "pct_ll", "pret_referinta_apv_total_lei",
        "total_volum_partida_mc", "total_valoare_minima_lei", "vmt_lei_mc",
        "pret_unitar_maxim_executie_lei_mc", "cheltuieli_exploatare_unitare_lei_mc",
        "pret_apv_lei_mc", "profit_partida_lei_mc",
    ],
    "seap_fise_calcul_sortimente.csv": [
        "source_file", "page_num", "ocolul_silvic", "partida_sumal", "partida_ff", "specia",
        "sortiment", "volum_brut_mc", "pret_unitar_lei_mc", "valoare_minima_lei", "observatii",
    ],
    "seap_devize_operatii.csv": [
        "source_file", "page_num", "directia_silvica", "ocolul_silvic", "partida", "nr_sumal",
        "categorie_lucrari", "row_type", "indicativ_deviz", "denumirea_operatiei", "distanta",
        "um", "cant", "procente", "nt", "ore", "pu", "manopera", "materiale_baza",
        "materiale_sporuri", "total_lei",
    ],
}
QA_FILE = "ocr_qa_pages.csv"  # not a seap_* file: the cost pipeline does not read it
QA_COLUMNS = [
    "source_file", "page_num", "doc_type", "model_used", "orientation_deg", "skew_deg",
    "checks_total", "checks_failed", "failed_checks", "verified", "cost_usd", "error",
]

# --- JSON schema for the model answer -----------------------------------------------------------


def _s(desc: str) -> dict:
    return {"type": ["string", "null"], "description": desc}


def _obj(props: dict[str, dict]) -> dict:
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def _rows(props: dict[str, dict]) -> dict:
    return {"type": "array", "items": _obj(props)}


CATALOG_ROW = {
    "nr_lot": _s("Nr. lot / nr. crt."),
    "ocolul_silvic": _s("Ocolul silvic on this row, if the table has such a column"),
    "proprietar": _s("Proprietar (e.g. RNP, UAT)"),
    "partida_nr_ocol": _s("Nr. partidă of the ocol (short number, e.g. '547 SR')"),
    "nr_sumal": _s("Nr. APV / SUMAL (usually 13 digits, e.g. 2600137802340)"),
    "denumire": _s("Denumire partidă (place name)"),
    "fel_taiere": _s("Felul tăierii (e.g. rase, prog, cons, igienă, accidentale)"),
    "up": _s("U.P. exactly as printed (Arabic or Roman numeral, e.g. '11', 'VII')"),
    "ua": _s("u.a. exactly as printed (e.g. '132 B', '45A1', '20A-21B')"),
    "suprafata_ha": _s("Suprafața (ha)"),
    "distanta_scos_apropiat_m": _s("Distanța de scos-apropiat (m)"),
    "volum_total_brut_mc": _s("Volum total brut (mc)"),
    "pret_unitar_maxim_lei_mc": _s("Preț unitar maxim exploatare (lei/mc)"),
    "valoare_exploatare_lei": _s("Valoare exploatare (lei)"),
    "garantie_1pct_lei": _s("Garanție 1% exploatare (lei)"),
    "transport_volum_mc": _s("Transport: volum (mc)"),
    "transport_distanta_medie": _s("Transport: distanța medie (km)"),
    "transport_pret_unitar": _s("Transport: preț unitar (lei/mc)"),
    "transport_valoare_lei": _s("Transport: valoare (lei)"),
    "valoare_totala_lei": _s("Valoare totală (lei)"),
    "garantie_totala_1pct_lei": _s("Garanție totală 1% (lei)"),
    "observatii": _s("Observații"),
    "is_total_row": {"type": "boolean", "description": "true for TOTAL / subtotal rows"},
}
FISA_LOT = {
    "partida_sumal": _s("Nr. APV / SUMAL of the lot (usually 13 digits)"),
    "partida_ff": _s("Partida number used by the ocol (short number), if printed"),
    "pct_ll": _s("% lemn de lucru, if printed"),
    "pret_referinta_apv_total_lei": _s("Preț de referință APV total (lei)"),
    "total_volum_partida_mc": _s("Total volum partidă (mc)"),
    "total_valoare_minima_lei": _s("Total valoare minimă / valoare totală sortimente (lei)"),
    "vmt_lei_mc": _s("VMT - valoarea medie a unui mc (lei/mc)"),
    "pret_unitar_maxim_executie_lei_mc": _s("Preț unitar maxim de execuție (lei/mc)"),
    "cheltuieli_exploatare_unitare_lei_mc": _s("Cheltuieli de exploatare unitare (lei/mc)"),
    "pret_apv_lei_mc": _s("Preț APV / preț de pornire (lei/mc)"),
    "profit_partida_lei_mc": _s("Profit (lei/mc)"),
    "units": _rows(
        {
            "up": _s("U.P. exactly as printed (Arabic or Roman numeral)"),
            "ua": _s("u.a. exactly as printed (e.g. '45 B', '12A1')"),
            "suprafata_ha": _s("Suprafața (ha)"),
            "volum_brut_mc": _s("Volum brut (mc)"),
            "volum_brut_comerciabil_mc": _s("Volum brut comerciabil / net (mc)"),
            "distanta_medie_apropiat": _s("Distanța medie de colectare / apropiat (m)"),
        }
    ),
}
SORTIMENT_ROW = {
    "partida_sumal": _s("Nr. APV / SUMAL the row belongs to"),
    "partida_ff": _s("Partida number used by the ocol, if printed"),
    "specia": _s("Specia / grupa de specii (e.g. MO, BR, FA, rășinoase)"),
    "sortiment": _s("Sortiment (e.g. 'Buștean gater >34 cm', 'lemn de foc')"),
    "volum_brut_mc": _s("Volum (mc)"),
    "pret_unitar_lei_mc": _s("Preț unitar (lei/mc)"),
    "valoare_minima_lei": _s("Valoare (lei)"),
    "observatii": _s("Observații"),
}
DEVIZ_ROW = {
    "categorie_lucrari": _s(
        "Section heading the row belongs to, as printed, e.g. 'A. Procesul tehnologic de "
        "recoltare', 'B. Procesul tehnologic de colectat', 'E. Procesul tehnologic de transport'"
    ),
    "row_type": {
        "type": "string",
        "enum": ["operation", "subtotal", "summary"],
        "description": "operation = one work line; subtotal = 'TOTAL A' etc.; summary = cote, "
        "'TOTAL A+B', 'TOTAL IV', 'TOTAL GENERAL' and other final lines",
    },
    "indicativ_deviz": _s("Indicativ (norm code), or the label of a total line"),
    "denumirea_operatiei": _s("Denumirea operației"),
    "distanta": _s("Distanța / clasa de distanță (e.g. '1751-2000')"),
    "um": _s("U.M. (e.g. mc, m3, ore, km)"),
    "cant": _s("Cantitate"),
    "procente": _s("Procente %"),
    "nt": _s("Normă de timp (NT)"),
    "ore": _s("Ore"),
    "pu": _s("Preț unitar"),
    "manopera": _s("Manoperă (lei)"),
    "materiale_baza": _s("Materiale de bază (lei)"),
    "materiale_sporuri": _s("Materiale / sporuri (lei)"),
    "total_lei": _s("Total (lei)"),
}
PAGE_SCHEMA = _obj(
    {
        "rotation_needed_deg": {
            "type": "integer",
            "enum": [0, 90, 180, 270],
            "description": "Degrees CLOCKWISE the image must still be rotated so the main text "
            "reads upright. 0 if it already reads normally.",
        },
        "doc_type": {
            "type": "string",
            "enum": ["catalog_partizi", "fisa_calcul", "deviz_exploatare", "general"],
        },
        "doc_title": _s("Main title of the page / document"),
        "directia_silvica": _s("Direcția Silvică named in the page header, without the prefix"),
        "ocolul_silvic": _s("Ocolul Silvic named in the page header, without the prefix"),
        "nr_inregistrare": _s("Registration number (Nr. ... / nr. înregistrare)"),
        "data_doc": _s("Document date as printed"),
        "partida_nr": _s("Partida number named in the header (deviz / fișă), if any"),
        "nr_sumal": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Every SUMAL / APV number printed on the page",
        },
        "full_text": {"type": "string", "description": "Full page text in reading order"},
        "catalog_rows": _rows(CATALOG_ROW),
        "fisa_lots": _rows(FISA_LOT),
        "sortimente": _rows(SORTIMENT_ROW),
        "deviz": _obj(
            {
                "partida": _s("Partida (number/name) of this deviz"),
                "nr_sumal": _s("SUMAL / APV number of this deviz"),
                "rows": _rows(DEVIZ_ROW),
            }
        ),
    }
)

SYSTEM_PROMPT = """You transcribe scanned Romanian forestry tender documents (SEAP, Romsilva / \
ocoale silvice) into JSON. The scans may be tilted, faint, stamped, partly handwritten or \
rotated.

Document types:
- catalog_partizi: "Catalogul partizilor / loturilor" (often Anexa 1 la caietul de sarcini). \
One row per lot: ocol, partida, nr. APV/SUMAL, denumire, fel tăiere, U.P., u.a., suprafață, \
distanță scos-apropiat, volum, preț unitar, valoare, garanție, transport.
- fisa_calcul: "Fișa de calcul a prețului / valorii minime" for one partida: rows per u.a. \
(U.P., u.a., suprafață, volum), the assortment table (specie, sortiment, volum, preț unitar, \
valoare) and the lot totals (total volum, valoare minimă, VMT, cheltuieli de exploatare, \
preț APV, profit). Put assortment lines in "sortimente" and the lot in "fisa_lots".
- deviz_exploatare: "Deviz de exploatare" with sections A. recoltare, B. colectare, \
C. sortare, D. încărcare, E. transport, their TOTAL lines, cote and TOTAL IV / TOTAL GENERAL.
- general: anything else (caiet de sarcini text, anunț, contract, ...).

Rules:
- Transcribe every value EXACTLY as printed: keep Romanian diacritics (ș ț ă î â), keep number \
formatting ("1.234,56", "88,00"), keep Roman numerals for U.P. Never compute, convert, \
round or fill in a value that is not printed. Use null for an empty or unreadable cell.
- Read table cells by column alignment, even when the scan is tilted; never shift a value into \
the neighbouring column. Header words (e.g. "VALOARE", "CANT", "U.M.") are never cell values.
- U.P. = unitate de producție (e.g. "11", "VII"); u.a. = unitate amenajistică (number plus \
optional letters/digits, e.g. "132 B", "45A1"). A SUMAL / APV number has about 13 digits \
and starts with the two-digit year (e.g. 2600137802340).
- Fill only the table arrays that exist on this page; the others are empty arrays.
- If the page is rotated or upside down, set rotation_needed_deg and still transcribe it."""

# --- numbers and checks -------------------------------------------------------------------------


def num(raw) -> float | None:
    """Romanian / OCR number -> float (validation only; the CSVs keep the verbatim text)."""
    if raw is None:
        return None
    s = re.sub(r"\s", "", str(raw)).rstrip("%")
    if not re.fullmatch(r"-?[\d.,]+", s) or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", "") if s.count(",") > 1 else s.replace(",", ".")
    elif s.count(".") > 1:
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
    try:
        return float(s)
    except ValueError:
        return None


def _close(a: float | None, b: float | None, tol: float = 0.02) -> bool | None:
    if a is None or b is None:
        return None
    return abs(a - b) <= max(tol * max(abs(a), abs(b)), 1.0)


def _sumal_ok(raw) -> bool | None:
    if not raw:
        return None
    d = re.sub(r"\D", "", str(raw))
    return 10 <= len(d) <= 14 and 8 <= int(d[:2]) <= 40


def check_page(ans: dict) -> list[tuple[str, bool]]:
    """Internal consistency checks; each returns (name, passed). Checks whose inputs are
    missing are skipped, so a page with no numbers has no checks."""
    out: list[tuple[str, bool]] = []

    def add(name: str, ok: bool | None) -> None:
        if ok is not None:
            out.append((name, ok))

    for i, r in enumerate(ans.get("catalog_rows") or []):
        if r.get("is_total_row"):
            continue
        v, p, val = (num(r.get(k)) for k in (
            "volum_total_brut_mc", "pret_unitar_maxim_lei_mc", "valoare_exploatare_lei"))
        add(f"catalog[{i}].vol_x_pret", _close(v * p, val) if v and p else None)
        g = num(r.get("garantie_1pct_lei"))
        add(f"catalog[{i}].garantie_1pct", _close(val * 0.01, g) if val and g else None)
        add(f"catalog[{i}].sumal", _sumal_ok(r.get("nr_sumal")))
    for i, lot in enumerate(ans.get("fisa_lots") or []):
        tv, vmt, tval = (num(lot.get(k)) for k in (
            "total_volum_partida_mc", "vmt_lei_mc", "total_valoare_minima_lei"))
        add(f"fisa[{i}].vol_x_vmt", _close(tv * vmt, tval, 0.03) if tv and vmt else None)
        add(f"fisa[{i}].sumal", _sumal_ok(lot.get("partida_sumal")))
        vols = [num(u.get("volum_brut_mc")) for u in lot.get("units") or []]
        if tv and vols and all(v is not None for v in vols) and len(vols) > 1:
            add(f"fisa[{i}].sum_units", _close(sum(vols), tv, 0.03))
    for i, r in enumerate(ans.get("sortimente") or []):
        v, p, val = (num(r.get(k)) for k in (
            "volum_brut_mc", "pret_unitar_lei_mc", "valoare_minima_lei"))
        add(f"sortiment[{i}].vol_x_pret", _close(v * p, val) if v and p and val else None)
    for i, r in enumerate((ans.get("deviz") or {}).get("rows") or []):
        if r.get("row_type") != "operation":
            continue
        parts = [num(r.get(k)) for k in ("manopera", "materiale_baza", "materiale_sporuri")]
        tot = num(r.get("total_lei"))
        if tot is not None and any(p is not None for p in parts):
            add(f"deviz[{i}].sum_parts", _close(sum(p or 0 for p in parts), tot))
        c, pu = num(r.get("cant")), num(r.get("pu"))
        if c and pu and tot and not any(parts):
            add(f"deviz[{i}].cant_x_pu", _close(c * pu, tot))
    return out


# --- image preparation --------------------------------------------------------------------------


def _ink(gray: np.ndarray) -> np.ndarray:
    """Boolean ink mask, Otsu threshold."""
    hist = np.bincount(gray.ravel(), minlength=256).astype(np.float64)
    w = np.cumsum(hist)
    mu = np.cumsum(hist * np.arange(256))
    total, mu_t = w[-1], mu[-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        between = (mu_t * w - mu * total) ** 2 / (w * (total - w))
    t = int(np.nanargmax(between))
    return gray <= t


def _profile_score(ys: np.ndarray, xs: np.ndarray, deg: float, bin_px: float = 1.0) -> float:
    """Sharpness of the ink profile across lines rotated by ``deg``: high when text lines are
    parallel to the x axis (sum of squared counts per ``bin_px``-high band)."""
    a = math.radians(deg)
    proj = ys * math.cos(a) - xs * math.sin(a)
    idx = np.floor((proj - proj.min()) / bin_px).astype(np.int64)
    hist = np.bincount(idx).astype(np.float64)
    return float(np.sum(hist**2))


def _ink_points(img: Image.Image, width: int = 1200, max_pts: int = 200_000):
    small = img.copy()
    small.thumbnail((width, width))
    mask = _ink(np.asarray(small))
    ys, xs = np.nonzero(mask)
    if len(ys) > max_pts:
        idx = np.random.default_rng(0).choice(len(ys), max_pts, replace=False)
        ys, xs = ys[idx], xs[idx]
    return ys.astype(np.float64), xs.astype(np.float64)


def _best_angle(ys: np.ndarray, xs: np.ndarray, max_deg: float) -> tuple[float, float]:
    coarse = np.arange(-max_deg, max_deg + 1e-9, 0.5)
    best = max(coarse, key=lambda d: _profile_score(ys, xs, d))
    fine = np.arange(best - 0.5, best + 0.5 + 1e-9, 0.05)
    best = max(fine, key=lambda d: _profile_score(ys, xs, d))
    return float(best), _profile_score(ys, xs, best)


def _line_rhythm(profile: np.ndarray) -> float:
    """How strongly a darkness profile alternates between ink and gaps (text-line rhythm),
    ignoring slow changes such as margins: mean absolute difference of the profile minus its
    smoothed version, relative to the mean."""
    k = np.ones(9) / 9
    smooth = np.convolve(profile, k, mode="same")
    return float(np.mean(np.abs(profile - smooth)) / (np.mean(profile) + 1e-9))


def lines_are_vertical(img: Image.Image) -> bool:
    """True when text lines run top-to-bottom (page scanned at 90/270 deg). At ~800 px the
    letters blur together but line gaps survive, so rows alternate ink/gap for horizontal text
    and columns do for vertical text."""
    small = img.copy()
    small.thumbnail((800, 800))
    dark = 255.0 - np.asarray(small, dtype=np.float64)
    if dark.mean() < 1.0:
        return False
    rows = _line_rhythm(dark.mean(axis=1))
    cols = _line_rhythm(dark.mean(axis=0))
    return cols > 1.3 * rows


def estimate_skew(img: Image.Image, max_deg: float = 8.0) -> float:
    """Small tilt (deg, counter-clockwise positive for PIL.rotate) that makes text lines level."""
    ys, xs = _ink_points(img)
    if len(ys) < 500:
        return 0.0
    best, _ = _best_angle(ys, xs, max_deg)
    return round(best, 2)


def prepare(img: Image.Image, deskew: bool) -> tuple[Image.Image, int, float]:
    """Grayscale, coarse orientation (0/90) and deskew. Returns (image, rotation_cw, skew)."""
    img = ImageOps.exif_transpose(img).convert("L")
    rot = 0
    if lines_are_vertical(img):
        img = img.rotate(90, expand=True, fillcolor=255)  # 90 deg counter-clockwise
        rot = 270  # = 270 deg clockwise; the model corrects a wrong guess (upside down)
    skew = estimate_skew(img) if deskew else 0.0
    if abs(skew) >= 0.1:
        img = img.rotate(skew, expand=True, fillcolor=255, resample=Image.BICUBIC)
    return img, rot, skew


def encode(img: Image.Image, max_side: int, quality: int = 85) -> str:
    im = img.copy()
    im.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="JPEG", quality=quality, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


# --- documents ----------------------------------------------------------------------------------


@dataclass
class Doc:
    path: Path
    rel: str
    sha256: str
    size: int
    pages: int = 0
    duplicate_of: str | None = None
    types: set[str] = field(default_factory=set)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def discover(root: Path) -> list[Doc]:
    docs: list[Doc] = []
    by_sha: dict[str, str] = {}

    def original_first(p: Path) -> tuple:  # "x.pdf" before "x (1).pdf" / "x (1) (2).pdf"
        copies = len(re.findall(r"\s*\(\d+\)", p.stem))
        return (p.parent.as_posix(), re.sub(r"\s*\(\d+\)", "", p.stem).lower(), copies, p.name)

    for p in sorted(root.rglob("*"), key=original_first):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if ext not in PDF_EXT | IMAGE_EXT:
            log.info("skip (not a PDF/image): %s", p.relative_to(root))
            continue
        d = Doc(p, p.relative_to(root).as_posix(), sha256_file(p), p.stat().st_size)
        try:
            if ext in PDF_EXT:
                with fitz.open(p) as pdf:
                    d.pages = pdf.page_count
            else:
                with Image.open(p) as im:
                    d.pages = getattr(im, "n_frames", 1)
        except Exception as e:  # noqa: BLE001 - a broken file must not stop the run
            log.warning("cannot open %s: %s", d.rel, e)
            continue
        d.duplicate_of = by_sha.get(d.sha256)
        by_sha.setdefault(d.sha256, d.rel)
        docs.append(d)
    return docs


def render_page(doc: Doc, page_idx: int, dpi: int) -> Image.Image:
    if doc.path.suffix.lower() in PDF_EXT:
        with fitz.open(doc.path) as pdf:
            pix = pdf[page_idx].get_pixmap(dpi=dpi, colorspace=fitz.csGRAY)
            return Image.frombytes("L", (pix.width, pix.height), pix.samples)
    with Image.open(doc.path) as im:
        im.seek(page_idx)
        return im.convert("L").copy()


# --- OpenRouter ---------------------------------------------------------------------------------


class Budget:
    def __init__(self, limit: float | None):
        self.limit, self.spent, self.lock = limit, 0.0, threading.Lock()

    def add(self, usd: float) -> None:
        with self.lock:
            self.spent += usd

    def exhausted(self) -> bool:
        return self.limit is not None and self.spent >= self.limit


class OpenRouter:
    def __init__(self, api_key: str, timeout: int, max_retries: int):
        self.key, self.timeout, self.max_retries = api_key, timeout, max_retries
        self.schema_unsupported: set[str] = set()

    def _post(self, body: dict) -> dict:
        req = urllib.request.Request(
            OPENROUTER_URL,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {self.key}",
                "Content-Type": "application/json",
                "X-Title": "seap-ocr",
            },
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def read_page(self, model: str, image_url: str, page_hint: str) -> tuple[dict, float]:
        structured = model not in self.schema_unsupported
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": page_hint + (
                        "" if structured else
                        "\nAnswer with ONE JSON object matching this JSON schema:\n"
                        + json.dumps(PAGE_SCHEMA, ensure_ascii=False)
                    )},
                    {"type": "image_url", "image_url": {"url": image_url}},
                ],
            },
        ]
        body: dict = {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": 16000,
            "usage": {"include": True},
        }
        if structured:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "seap_page", "strict": True, "schema": PAGE_SCHEMA},
            }
            body["provider"] = {"require_parameters": True}
        else:
            body["response_format"] = {"type": "json_object"}

        last: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                resp = self._post(body)
                if "error" in resp:
                    raise RuntimeError(json.dumps(resp["error"])[:500])
                content = resp["choices"][0]["message"]["content"] or ""
                cost = float((resp.get("usage") or {}).get("cost") or 0.0)
                return parse_json(content), cost
            except urllib.error.HTTPError as e:
                text = e.read().decode("utf-8", "replace")[:500]
                if e.code in (400, 404) and structured and (
                    "response_format" in text or "structured" in text or "No endpoints" in text
                ):
                    log.warning("%s: no structured-output endpoint, using json_object", model)
                    self.schema_unsupported.add(model)
                    return self.read_page(model, image_url, page_hint)
                if e.code in (400, 401, 402, 403):
                    raise RuntimeError(f"HTTP {e.code}: {text}") from e
                last = RuntimeError(f"HTTP {e.code}: {text}")
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError,
                    RuntimeError) as e:
                last = e
            time.sleep(min(60, 2 ** attempt + 0.5 * attempt))
        raise RuntimeError(f"{model}: giving up after {self.max_retries} attempts: {last}")


def parse_json(content: str) -> dict:
    s = content.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    if not s.startswith("{"):
        i, j = s.find("{"), s.rfind("}")
        s = s[i : j + 1] if i >= 0 and j > i else s
    return json.loads(s)


# --- one page -----------------------------------------------------------------------------------


@dataclass
class PageResult:
    doc: Doc
    page_num: int
    answer: dict | None
    model: str | None
    rotation: int
    skew: float
    checks: list[tuple[str, bool]]
    verified: bool
    cost: float
    error: str | None = None


class Reader:
    def __init__(self, args: argparse.Namespace, client: OpenRouter | None, budget: Budget):
        self.a, self.client, self.budget = args, client, budget
        self.cache_dir = Path(args.out) / "_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def _cache_path(self, doc: Doc, page_num: int, model: str, rot: int) -> Path:
        key = f"{doc.sha256}|{page_num}|{model}|{rot}|{self.a.dpi}|{self.a.max_side}|{PROMPT_VERSION}"
        return self.cache_dir / f"{hashlib.sha256(key.encode()).hexdigest()[:24]}.json"

    def _ask(self, doc: Doc, page_num: int, model: str, img: Image.Image, rot: int):
        cp = self._cache_path(doc, page_num, model, rot)
        if cp.exists():
            return json.loads(cp.read_text(encoding="utf-8")), 0.0
        if self.budget.exhausted():
            raise RuntimeError("budget exhausted (--max-cost)")
        hint = f"File: {doc.rel}, page {page_num} of {doc.pages}."
        ans, cost = self.client.read_page(model, encode(img, self.a.max_side), hint)
        self.budget.add(cost)
        cp.write_text(json.dumps(ans, ensure_ascii=False), encoding="utf-8")
        return ans, cost

    def _read(self, doc: Doc, page_num: int, model: str, img: Image.Image, rot: int):
        """Read once; rotate and read again if the model says the page is still rotated."""
        ans, cost = self._ask(doc, page_num, model, img, rot)
        extra = int(ans.get("rotation_needed_deg") or 0) % 360
        if extra:
            img = img.rotate(-extra, expand=True, fillcolor=255)
            rot = (rot + extra) % 360
            ans2, c2 = self._ask(doc, page_num, model, img, rot)
            cost += c2
            if int(ans2.get("rotation_needed_deg") or 0) % 360 == 0:
                ans = ans2
        return ans, cost, rot, img

    def page(self, doc: Doc, page_idx: int) -> PageResult:
        page_num = page_idx + 1
        try:
            raw = render_page(doc, page_idx, self.a.dpi)
            img, rot, skew = prepare(raw, not self.a.no_deskew)
            if self.a.dry_run:
                prev = Path(self.a.out) / "_preview"
                prev.mkdir(parents=True, exist_ok=True)
                name = re.sub(r"[^\w.-]+", "_", doc.rel)
                im = img.copy()
                im.thumbnail((self.a.max_side, self.a.max_side))
                im.save(prev / f"{name}_p{page_num:03d}.jpg", quality=80)
                return PageResult(doc, page_num, None, None, rot, skew, [], False, 0.0)
            ans, cost, rot, img = self._read(doc, page_num, self.a.model, img, rot)
            model = self.a.model
            checks = check_page(ans)
            failed = sum(not ok for _, ok in checks)
            verified = False
            if (
                self.a.verify_model
                and checks
                and failed / len(checks) > self.a.verify_threshold
            ):
                try:
                    ans2, c2, rot2, _ = self._read(doc, page_num, self.a.verify_model, img, rot)
                    cost += c2
                    checks2 = check_page(ans2)
                    failed2 = sum(not ok for _, ok in checks2)
                    verified = True
                    if checks2 and failed2 / len(checks2) < failed / len(checks):
                        ans, checks, model, rot = ans2, checks2, self.a.verify_model, rot2
                except RuntimeError as e:
                    log.warning("%s p%d: verify failed: %s", doc.rel, page_num, e)
            return PageResult(doc, page_num, ans, model, rot, skew, checks, verified, cost)
        except Exception as e:  # noqa: BLE001 - one bad page must not stop the run
            log.error("%s p%d: %s", doc.rel, page_num, e)
            return PageResult(doc, page_num, None, None, 0, 0.0, [], False, 0.0, str(e)[:300])


# --- CSV assembly -------------------------------------------------------------------------------


def _v(x) -> str:
    if x is None:
        return ""
    if isinstance(x, bool):
        return "true" if x else "false"
    return str(x).strip()


def build_rows(results: list[PageResult]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {k: [] for k in COLUMNS}
    out[QA_FILE] = []
    for r in sorted(results, key=lambda x: (x.doc.rel, x.page_num)):
        a = r.answer
        failed = [n for n, ok in r.checks if not ok]
        out[QA_FILE].append(
            {
                "source_file": r.doc.rel,
                "page_num": r.page_num,
                "doc_type": (a or {}).get("doc_type"),
                "model_used": r.model,
                "orientation_deg": r.rotation,
                "skew_deg": r.skew,
                "checks_total": len(r.checks),
                "checks_failed": len(failed),
                "failed_checks": "; ".join(failed),
                "verified": r.verified,
                "cost_usd": round(r.cost, 6),
                "error": r.error,
            }
        )
        if not a:
            continue
        base = {"source_file": r.doc.rel, "page_num": r.page_num}
        ds, os_ = a.get("directia_silvica"), a.get("ocolul_silvic")
        r.doc.types.add(a.get("doc_type") or "general")
        out["seap_pagini_ocr.csv"].append(
            {
                **base,
                "sha256": r.doc.sha256,
                "total_pages": r.doc.pages,
                "doc_type": a.get("doc_type"),
                "orientation_deg": r.rotation,
                "directia_silvica": ds,
                "ocolul_silvic": os_,
                "nr_inregistrare": a.get("nr_inregistrare"),
                "data_doc": a.get("data_doc"),
                "partida_nr": a.get("partida_nr"),
                "nr_sumal": "; ".join(a.get("nr_sumal") or []),
                "full_text": a.get("full_text"),
            }
        )
        for row in a.get("catalog_rows") or []:
            out["seap_catalog_partizi.csv"].append(
                {**base, "doc_title": a.get("doc_title"), **row,
                 "ocolul_silvic": row.get("ocolul_silvic") or os_}
            )
        for lot in a.get("fisa_lots") or []:
            lot_cols = {k: v for k, v in lot.items() if k != "units"}
            for u in lot.get("units") or [{}]:
                out["seap_fise_calcul_partizi.csv"].append(
                    {**base, "directia_silvica": ds, "ocolul_silvic": os_, **lot_cols, **u}
                )
        for s in a.get("sortimente") or []:
            out["seap_fise_calcul_sortimente.csv"].append({**base, "ocolul_silvic": os_, **s})
        dv = a.get("deviz") or {}
        for row in dv.get("rows") or []:
            out["seap_devize_operatii.csv"].append(
                {
                    **base,
                    "directia_silvica": ds,
                    "ocolul_silvic": os_,
                    "partida": dv.get("partida") or a.get("partida_nr"),
                    "nr_sumal": dv.get("nr_sumal"),
                    **row,
                }
            )
    return out


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({c: _v(r.get(c)) for c in columns})
    tmp.replace(path)


def write_outputs(out_dir: Path, docs: list[Doc], results: list[PageResult]) -> dict[str, int]:
    tables = build_rows(results)
    tables["seap_fisiere_index.csv"] = [
        {
            "file_name": d.rel,
            "sha256": d.sha256,
            "size_bytes": d.size,
            "is_duplicate": d.duplicate_of is not None,
            "duplicate_of": d.duplicate_of,
            "page_count": d.pages,
            "detected_types": "; ".join(sorted(d.types)),
        }
        for d in docs
    ]
    counts = {}
    for name, rows in tables.items():
        write_csv(out_dir / name, COLUMNS.get(name, QA_COLUMNS), rows)
        counts[name] = len(rows)
    return counts


# --- main ---------------------------------------------------------------------------------------


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$", line)
        if m and not line.lstrip().startswith("#"):
            os.environ.setdefault(m.group(1), m.group(2).strip().strip("'\""))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    here = Path(__file__).resolve().parent
    p = argparse.ArgumentParser(
        description="OCR SEAP tender scans with a vision model on OpenRouter -> seap_*.csv",
    )
    p.add_argument("seap_dir", type=Path, help="Folder with the SEAP PDFs (searched recursively)")
    p.add_argument("--out", type=Path, default=here / "output", help="Output folder for the CSVs")
    p.add_argument("--model", default=os.environ.get("SEAP_OCR_MODEL", DEFAULT_MODEL))
    p.add_argument(
        "--verify-model",
        default=os.environ.get("SEAP_OCR_VERIFY_MODEL", DEFAULT_VERIFY_MODEL),
        help="Second model for pages that fail the arithmetic checks ('' to disable)",
    )
    p.add_argument("--verify-threshold", type=float, default=0.0,
                   help="Verify when more than this share of a page's checks fail (default 0)")
    p.add_argument("--dpi", type=int, default=300)
    p.add_argument("--max-side", type=int, default=2400, help="Longest image side sent (px)")
    p.add_argument("--no-deskew", action="store_true")
    p.add_argument("--workers", type=int, default=4, help="Pages read in parallel")
    p.add_argument("--max-cost", type=float, default=None, help="Stop after this many USD")
    p.add_argument("--limit-pages", type=int, default=None, help="Only the first N pages (test)")
    p.add_argument("--only", default=None, help="Only files whose path contains this text")
    p.add_argument("--include-duplicates", action="store_true",
                   help="Also read byte-identical copies of a file (skipped by default)")
    p.add_argument("--dry-run", action="store_true",
                   help="Render/orient/deskew only, save previews to <out>/_preview, no API calls")
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--max-retries", type=int, default=5)
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    load_dotenv(here / ".env")
    a = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if a.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    if not a.seap_dir.is_dir():
        log.error("not a folder: %s", a.seap_dir)
        return 2
    a.out.mkdir(parents=True, exist_ok=True)

    client = None
    if not a.dry_run:
        key = os.environ.get("OPENROUTER_API_KEY")
        if not key:
            log.error("OPENROUTER_API_KEY is not set (environment or %s)", here / ".env")
            return 2
        client = OpenRouter(key, a.timeout, a.max_retries)

    docs = discover(a.seap_dir)
    if a.only:
        docs = [d for d in docs if a.only.lower() in d.rel.lower()]
    todo = [
        (d, i)
        for d in docs
        if d.duplicate_of is None or a.include_duplicates
        for i in range(d.pages)
    ]
    if a.limit_pages:
        todo = todo[: a.limit_pages]
    n_dup = sum(d.duplicate_of is not None for d in docs)
    log.info("%d files (%d byte-identical duplicates skipped), %d pages to read with %s",
             len(docs), 0 if a.include_duplicates else n_dup, len(todo),
             "no model (dry run)" if a.dry_run else a.model)
    if not todo:
        log.error("no pages found in %s", a.seap_dir)
        return 1

    budget = Budget(a.max_cost)
    reader = Reader(a, client, budget)
    results: list[PageResult] = []
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
        futs = {ex.submit(reader.page, d, i): (d, i) for d, i in todo}
        for n, fut in enumerate(as_completed(futs), start=1):
            r = fut.result()
            results.append(r)
            fails = sum(not ok for _, ok in r.checks)
            log.info(
                "[%d/%d] %s p%d %s rot=%d skew=%.2f checks=%d/%d%s cost=$%.4f total=$%.2f",
                n, len(todo), r.doc.rel, r.page_num,
                (r.answer or {}).get("doc_type", "-"), r.rotation, r.skew,
                len(r.checks) - fails, len(r.checks), " verified" if r.verified else "",
                r.cost, budget.spent,
            )

    if a.dry_run:
        log.info("dry run done in %.0fs; previews in %s", time.time() - t0, a.out / "_preview")
        return 0
    counts = write_outputs(a.out, docs, results)
    errors = sum(r.error is not None for r in results)
    checks = sum(len(r.checks) for r in results)
    failed = sum(not ok for r in results for _, ok in r.checks)
    log.info("done in %.0fs, spent $%.2f, %d page errors", time.time() - t0, budget.spent, errors)
    log.info("checks passed: %d/%d", checks - failed, checks)
    for name, c in counts.items():
        log.info("  %-34s %6d rows", name, c)
    log.info("next: forestguard costdata run --csv-dir %s --force", a.out.resolve())
    return 0 if errors == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

"""Normalizers for OCR-extracted SEAP values [R-NORM-1..10].

Every parser returns ``(value, flags)``: ``value`` is ``None`` when the text cannot be read
(never 0), ``flags`` lists what was assumed or repaired so the caller can carry it to ``qa_flags``.
"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

# --- text keys -----------------------------------------------------------------------------------

_CEDILLA = str.maketrans({"ş": "ș", "ţ": "ț", "Ş": "Ș", "Ţ": "Ț"})
_PREFIXES = re.compile(
    r"^\s*(direc[tț]ia\s+silvic[aă]|d\.?\s*s\.?|ocolul\s+silvic|o\.?\s*s\.?|u\.?\s*p\.?)\s+",
    re.IGNORECASE,
)


def display_name(s: str | None) -> str | None:
    """NFC, cedilla -> comma-below, collapsed whitespace, without DS/OS/UP prefixes."""
    if s is None:
        return None
    s = unicodedata.normalize("NFC", s).translate(_CEDILLA)
    s = re.sub(r"\s+", " ", s.replace("_", " ")).strip()
    s = _PREFIXES.sub("", s).strip()
    return s or None


def strip_diacritics(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")


def name_key(s: str | None) -> str | None:
    """Match key: display form, casefolded, no diacritics, non-alphanumerics -> single space."""
    d = display_name(s)
    if d is None:
        return None
    k = re.sub(r"[^a-z0-9]+", " ", strip_diacritics(d).casefold()).strip()
    return k or None


def similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


# --- numbers -------------------------------------------------------------------------------------

# Character confusions seen in the Tesseract output of SEAP tables (digit context only).
_OCR_DIGITS = str.maketrans(
    {
        "B": "8",
        "g": "9",
        "ô": "6",
        "ö": "6",
        "S": "5",
        "s": "5",
        "O": "0",
        "o": "0",
        "l": "1",
        "I": "1",
        "i": "1",
        "T": "7",
        "Z": "2",
        "z": "2",
        "D": "0",
    }
)
_PCT_TAIL = re.compile(r"(%|0/0|o/o)$")


def parse_number(raw: str | None) -> tuple[float | None, list[str]]:
    """Parse a number written by a Romanian document and read by OCR.

    Handles ``1.234,56``, ``56.33.58`` (thousands dots), ``70.00%`` / ``100.000/0`` (percent,
    returned as the percent value, flag ``percent``) and single-letter OCR confusions
    (``29B6.20`` -> 2986.20, flag ``ocr_repaired``). Anything else unreadable -> ``None``.
    """
    flags: list[str] = []
    if raw is None:
        return None, flags
    s = raw.strip().replace(" ", "").replace(" ", "")
    if not s:
        return None, flags
    if _PCT_TAIL.search(s):
        s = _PCT_TAIL.sub("", s)
        flags.append("percent")
    neg = s.startswith("-")
    s = s.lstrip("-+")
    if re.search(r"[^0-9.,]", s):
        repaired = s.translate(_OCR_DIGITS)
        # only accept a repair when letters were a minority of the characters
        n_letters = sum(not c.isdigit() and c not in ".," for c in s)
        if re.fullmatch(r"[0-9.,]+", repaired) and n_letters <= max(1, len(s) // 4):
            s = repaired
            flags.append("ocr_repaired")
        else:
            return None, [*flags, "parse_error"]
    if not re.search(r"\d", s):
        return None, [*flags, "parse_error"]
    s = s.strip(".,")
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        thou = "." if dec == "," else ","
        s = s.replace(thou, "").replace(dec, ".")
    elif "," in s:
        # Romanian documents use a decimal comma; several commas can only be thousands
        s = s.replace(",", "") if s.count(",") > 1 else s.replace(",", ".")
    if s.count(".") > 1:  # "56.33.58": every dot but the last is a thousands separator
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
        flags.append("separator_inferred")
    try:
        v = float(s)
    except ValueError:
        return None, [*flags, "parse_error"]
    return (-v if neg else v), flags


def parse_range_m(raw: str | None) -> float | None:
    """Midpoint of a distance class such as ``TAF 1751-2000m`` or ``51-100m`` (metres)."""
    if not raw:
        return None
    m = re.search(r"(\d{1,5})\s*[-–]\s*(\d{1,5})\s*m\b", raw)
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    return (a + b) / 2 if a < b else None


# --- forestry codes ------------------------------------------------------------------------------

_ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100}


def roman_to_int(s: str) -> int | None:
    s = s.upper()
    if not s or any(c not in _ROMAN for c in s):
        return None
    total, prev = 0, 0
    for c in reversed(s):
        v = _ROMAN[c]
        total = total - v if v < prev else total + v
        prev = max(prev, v)
    return total


def parse_up(raw: str | None) -> tuple[int | None, list[str]]:
    """UP number from ``10``, ``10.0``, ``UP IV``, ``U.P. IV Valea Rea`` [R-NORM-2]."""
    if raw is None or not str(raw).strip():
        return None, []
    s = display_name(str(raw)) or ""
    m = re.match(r"^(\d{1,3})(?:\.0+)?\b", s)
    if m:
        n = int(m.group(1))
        return (n, []) if 1 <= n <= 99 else (None, ["up_out_of_range"])
    m = re.match(r"^([IVXLC]+)\b", s, re.IGNORECASE)
    if m and (n := roman_to_int(m.group(1))) and 1 <= n <= 99:
        return n, []
    return None, ["parse_error:up"]


def ua_key(raw: str | None) -> str | None:
    """``12 a`` -> ``12A``, ``45 b1`` -> ``45B1`` [R-NORM-3]."""
    if raw is None:
        return None
    s = re.sub(r"[^0-9A-Z]", "", strip_diacritics(str(raw)).upper())
    s = re.sub(r"^0+(?=\d)", "", s)
    return s or None


def ua_parent(key: str) -> str | None:
    """``45B1`` -> ``45B``; ``45B`` -> ``45``; ``45`` -> None (one relaxation step)."""
    m = re.fullmatch(r"(\d+)([A-Z]*)(\d*)", key)
    if not m:
        return None
    num, letters, sub = m.groups()
    if sub:
        return num + letters
    if letters:
        return num
    return None


def sumal_code(raw: str | None) -> str | None:
    """Digits of a SUMAL APV / lot number; ``None`` if fewer than 6 digits."""
    if raw is None:
        return None
    d = re.sub(r"\D", "", str(raw))
    return d if len(d) >= 6 else None


def codes_match(a: str | None, b: str | None) -> bool:
    """Same SUMAL code, allowing OCR to glue up to 3 trailing characters onto one of them."""
    if not a or not b:
        return False
    short, long_ = sorted((a, b), key=len)
    return long_.startswith(short) and len(long_) - len(short) <= 3 and len(short) >= 8


def year_from_sumal(code: str | None) -> int | None:
    """SUMAL APV numbers start with the two-digit year of issue (``24…`` -> 2024)."""
    if not code or len(code) < 2:
        return None
    y = 2000 + int(code[:2])
    return y if 2008 <= y <= 2040 else None

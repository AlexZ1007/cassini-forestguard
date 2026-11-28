"""CSV to (Geo)Parquet converter, incl. SUMAL column mapping and pseudonymisation.

Implements D3-D8 minimum schemas (SPECS section 2) and the CSV -> Parquet step. Each kind is
described by one ``Kind`` entry: header aliases, typed SQL expressions and validation checks.
Rows failing a check are written to ``<dest>.rejects.csv`` with a ``reject_reason`` column [D5].
See ``docs/tables.md`` for the resulting contract.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

import duckdb

DEFAULT_SALT = "forestguard-dev-salt"  # override with FORESTGUARD_SALT in real deployments

# D5: canonical column -> accepted source headers of the SUMAL CSV export (case/space-insensitive).
# Edit here when the real export uses different names; docs/tables.md mirrors this dict.
SUMAL_COLUMNS: dict[str, list[str]] = {
    "permit_id": ["permit_id", "Nr. aviz", "Numar aviz", "NUMAR_AVIZ"],
    "emitted_at": ["emitted_at", "Data emitere", "Data emiterii", "DATA_EMITERE"],
    "lon": ["lon", "Longitudine", "Long", "X"],
    "lat": ["lat", "Latitudine", "Lat", "Y"],
    "volume_m3": ["volume_m3", "Volum (mc)", "Volum total", "VOLUM_MC"],
    "species": ["species", "Specie", "Specii"],
    "holder": ["holder", "Beneficiar", "Titular", "Detinator"],
    "vehicle_id": ["vehicle_id", "Nr. inmatriculare", "Mijloc transport", "NR_AUTO"],
}

_TS = "TRY_CAST({c} AS TIMESTAMPTZ)::TIMESTAMP"  # session TimeZone is UTC -> naive UTC
_DBL = "TRY_CAST({c} AS DOUBLE)"


def _coord_checks(lon: str = "lon", lat: str = "lat") -> list[tuple[str, str]]:
    return [
        (f"{lon} IS NULL OR {lon} NOT BETWEEN -180 AND 180", f"invalid {lon}"),
        (f"{lat} IS NULL OR {lat} NOT BETWEEN -90 AND 90", f"invalid {lat}"),
    ]


@dataclass(frozen=True)
class Kind:
    columns: dict[str, list[str]]  # canonical -> source header aliases
    required: list[str]  # canonical columns that must exist in the header
    typed: dict[str, str]  # canonical -> SQL expression ({c} = the text column) for typed cols
    checks: list[tuple[str, str]]  # (SQL condition on typed cols that marks a bad row, reason)
    order_by: str | None = None
    partitioned: bool = False
    geo: bool = False


def _plain(*names: str) -> dict[str, list[str]]:
    return {n: [n] for n in names}


KINDS: dict[str, Kind] = {
    # D3
    "tachograph": Kind(
        columns=_plain(
            "vehicle_id", "ts", "lon", "lat", "speed_kmh", "heading", "driver_card_id", "activity"
        ),
        required=["vehicle_id", "ts", "lon", "lat", "speed_kmh"],
        typed={
            "ts": _TS,
            "lon": _DBL,
            "lat": _DBL,
            "speed_kmh": _DBL,
            "heading": _DBL,
            "activity": "lower({c})",
        },
        checks=[
            ("vehicle_id IS NULL", "missing vehicle_id"),
            ("ts IS NULL", "invalid ts"),
            *_coord_checks(),
            ("speed_kmh IS NULL OR speed_kmh < 0", "invalid speed_kmh"),
            (
                "activity IS NOT NULL AND activity NOT IN ('drive','rest','work','available')",
                "invalid activity",
            ),
        ],
        order_by="vehicle_id, ts",
        partitioned=True,
    ),
    # D4
    "toll": Kind(
        columns=_plain(
            "vehicle_id",
            "plate",
            "gantry_id",
            "gantry_lon",
            "gantry_lat",
            "ts",
            "road",
            "direction",
        ),
        required=["vehicle_id", "plate", "gantry_id", "gantry_lon", "gantry_lat", "ts"],
        typed={"ts": _TS, "gantry_lon": _DBL, "gantry_lat": _DBL},
        checks=[
            ("vehicle_id IS NULL", "missing vehicle_id"),
            ("plate IS NULL", "missing plate"),
            ("gantry_id IS NULL", "missing gantry_id"),
            ("ts IS NULL", "invalid ts"),
            *_coord_checks("gantry_lon", "gantry_lat"),
        ],
        order_by="vehicle_id, ts",
        partitioned=True,
    ),
    # D5 (pseudonymised holder / vehicle_id, see _sumal_typed)
    "sumal": Kind(
        columns=SUMAL_COLUMNS,
        required=["permit_id", "emitted_at", "lon", "lat"],
        typed={"emitted_at": _TS, "lon": _DBL, "lat": _DBL, "volume_m3": _DBL},
        checks=[
            ("permit_id IS NULL", "missing permit_id"),
            ("emitted_at IS NULL", "invalid emitted_at"),
            *_coord_checks(),
        ],
        order_by="emitted_at, permit_id",
        geo=True,
    ),
    # D6 (warehouses)
    "deposits": Kind(
        columns=_plain(
            "deposit_id", "name", "lon", "lat", "footprint", "registered", "source", "confidence"
        ),
        required=["deposit_id", "lon", "lat", "registered"],
        typed={
            "lon": _DBL,
            "lat": _DBL,
            "registered": (
                "CASE lower({c}) WHEN 'true' THEN true WHEN '1' THEN true WHEN 'yes' THEN true "
                "WHEN 'false' THEN false WHEN '0' THEN false WHEN 'no' THEN false END"
            ),
            "source": "COALESCE({c}, 'flypix')",
            "confidence": "CASE WHEN TRY_CAST({c} AS DOUBLE) BETWEEN 0 AND 1 "
            "THEN TRY_CAST({c} AS DOUBLE) END",
            "footprint": "TRY(ST_GeomFromText({c}))",
        },
        checks=[
            ("deposit_id IS NULL", "missing deposit_id"),
            *_coord_checks(),
            ("registered IS NULL", "invalid registered"),
        ],
        order_by="deposit_id",
        geo=True,
    ),
    # D8
    "vehicles": Kind(
        columns=_plain("vehicle_id", "plate", "class", "capacity_m3", "country"),
        required=["vehicle_id", "plate", "class"],
        typed={"class": "lower({c})", "capacity_m3": _DBL},
        checks=[
            ("vehicle_id IS NULL", "missing vehicle_id"),
            ("plate IS NULL", "missing plate"),
            (
                "\"class\" IS NULL OR \"class\" NOT IN ('log_truck','trailer','van','other')",
                "invalid class",
            ),
            ("capacity_m3 < 0", "invalid capacity_m3"),
        ],
        order_by="vehicle_id",
    ),
}

# Output column order (canonical schema), excluding the derived ``geom`` / ``day``.
OUTPUT_COLUMNS: dict[str, list[str]] = {k: list(v.columns) for k, v in KINDS.items()}


@dataclass
class ConvertReport:
    kind: str
    src: Path
    dest: Path
    rows_in: int
    rows_ok: int
    rows_rejected: int
    rejects_path: Path

    def __str__(self) -> str:
        return (
            f"{self.kind}: {self.rows_in} rows in, {self.rows_ok} ok, "
            f"{self.rows_rejected} rejected -> {self.dest} (rejects: {self.rejects_path})"
        )


def get_salt() -> str:
    """Pseudonymisation salt: FORESTGUARD_SALT env var, else a dev default."""
    return os.environ.get("FORESTGUARD_SALT", DEFAULT_SALT)


def pseudonymise(value: str, salt: str | None = None) -> str:
    """Python twin of the SQL pseudonymisation (16 hex chars of sha256(salt + normalised value))."""
    import hashlib

    norm = re.sub(r"[^A-Za-z0-9]", "", value).upper()
    return hashlib.sha256(((salt or get_salt()) + norm).encode()).hexdigest()[:16]


def _norm_header(h: str) -> str:
    return re.sub(r"\s+", " ", h.strip()).lower()


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _ident(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


# curated output path per kind, relative to <data_dir>/curated (ARCHITECTURE section 3)
CURATED_PATHS = {
    "tachograph": "tachograph",
    "toll": "toll",
    "sumal": "sumal_permits.parquet",
    "deposits": "deposits.parquet",
    "vehicles": "vehicles.parquet",
}


def curated_dest(data_dir: Path, kind: str) -> Path:
    return Path(data_dir) / "curated" / CURATED_PATHS[kind]


def rejects_path_for(dest: Path) -> Path:
    return dest.with_name(dest.name + ".rejects.csv")


def convert_csv(src: Path, dest: Path, kind: str) -> ConvertReport:
    """Convert one CSV to curated (Geo)Parquet [D3-D8].

    ``dest`` is a directory for ``tachograph``/``toll`` (``day=YYYY-MM-DD/`` partitions) and a
    ``.parquet`` file for the other kinds. Invalid rows go to ``<dest>.rejects.csv``.
    """
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r}; expected one of {sorted(KINDS)}")
    spec = KINDS[kind]
    src, dest = Path(src), Path(dest)

    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; SET TimeZone='UTC'")
    con.execute(
        "CREATE TEMP TABLE raw AS SELECT row_number() OVER () AS _row, * "
        "FROM read_csv(?, all_varchar=true, header=true)",
        [str(src)],
    )
    header = {_norm_header(r[0]): r[0] for r in con.execute("DESCRIBE raw").fetchall()}

    # 1. map source headers -> canonical names (text, trimmed, '' -> NULL)
    mapped = []
    for canon, aliases in spec.columns.items():
        found = next((header[_norm_header(a)] for a in aliases if _norm_header(a) in header), None)
        if found is None and canon in spec.required:
            raise ValueError(f"{src.name}: missing required column {canon!r} (accepted: {aliases})")
        expr = f"NULLIF(TRIM({_ident(found)}), '')" if found else "NULL::VARCHAR"
        mapped.append(f"{expr} AS {_ident(canon)}")
    con.execute(f"CREATE TEMP TABLE mapped AS SELECT _row, {', '.join(mapped)} FROM raw")

    # 2. cast to the canonical types (+ pseudonymise SUMAL personal data)
    typed = {c: e.format(c=_ident(c)) for c, e in spec.typed.items()}
    if kind == "sumal":
        norm = "upper(regexp_replace({c}, '[^A-Za-z0-9]', '', 'g'))"
        h = f"substr(sha256({_q(get_salt())} || {norm}), 1, 16)"
        typed["holder"] = f"CASE WHEN holder IS NOT NULL THEN {h.format(c='holder')} END"
        typed["vehicle_id"] = (
            f"CASE WHEN vehicle_id IS NOT NULL THEN {h.format(c='vehicle_id')} END"
        )
    select = [f"{typed[c]} AS {_ident(c)}" if c in typed else _ident(c) for c in spec.columns]
    con.execute(f"CREATE TEMP TABLE typed AS SELECT _row, {', '.join(select)} FROM mapped")

    # 3. validate: first failing check names the reject reason
    cases = " ".join(f"WHEN {cond} THEN {_q(reason)}" for cond, reason in spec.checks)
    con.execute(
        f"CREATE TEMP TABLE parsed AS SELECT *, CASE {cases} END AS reject_reason FROM typed"
    )

    # 4. rejects
    rejects = rejects_path_for(dest)
    rejects.parent.mkdir(parents=True, exist_ok=True)
    con.execute(
        "COPY (SELECT raw.* EXCLUDE (_row), p.reject_reason FROM raw JOIN parsed p USING (_row) "
        f"WHERE p.reject_reason IS NOT NULL ORDER BY _row) TO {_q(str(rejects))} (HEADER)"
    )

    # 5. write good rows
    cols = ", ".join(_ident(c) for c in spec.columns)
    if spec.geo:
        cols += ", ST_Point(lon, lat) AS geom"
    good = (
        f"SELECT {cols}{", strftime(ts, '%Y-%m-%d') AS day" if spec.partitioned else ''} "
        "FROM parsed WHERE reject_reason IS NULL"
    )
    if spec.order_by:
        good += f" ORDER BY {spec.order_by}"
    if spec.partitioned:
        dest.mkdir(parents=True, exist_ok=True)
        pattern = f"{src.stem}_{{i}}"
        con.execute(
            f"COPY ({good}) TO {_q(str(dest))} (FORMAT parquet, PARTITION_BY (day), "
            f"OVERWRITE_OR_IGNORE, FILENAME_PATTERN {_q(pattern)})"
        )
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        con.execute(f"COPY ({good}) TO {_q(str(dest))} (FORMAT parquet)")

    rows_in = con.execute("SELECT count(*) FROM parsed").fetchone()[0]
    rejected = con.execute(
        "SELECT count(*) FROM parsed WHERE reject_reason IS NOT NULL"
    ).fetchone()[0]
    con.close()
    return ConvertReport(kind, src, dest, rows_in, rows_in - rejected, rejected, rejects)

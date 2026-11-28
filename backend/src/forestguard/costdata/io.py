"""Storage helpers: deterministic Parquet / GeoParquet writes, stage manifests, cached HTTP."""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import logging
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from forestguard.costdata.config import CODE_VERSION

log = logging.getLogger(__name__)
USER_AGENT = "forestguard-costdata/0.1 (research dataset builder)"


# --- hashing -------------------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def short_hash(*parts: object, n: int = 16) -> str:
    return hashlib.sha256("\x1f".join(map(str, parts)).encode()).hexdigest()[:n]


_CODE_HASH: str | None = None


def _code_hash() -> str:
    """Hash of the costdata package sources, so code changes invalidate stage outputs."""
    global _CODE_HASH
    if _CODE_HASH is None:
        pkg = Path(__file__).resolve().parent
        h = hashlib.sha256()
        for f in sorted(pkg.rglob("*.py")):
            h.update(f.relative_to(pkg).as_posix().encode())
            h.update(f.read_bytes())
        _CODE_HASH = h.hexdigest()[:16]
    return _CODE_HASH


def fingerprint(files: Iterable[Path], *extra: str) -> str:
    """Hash of input file contents + extra strings (config hashes, code version)."""
    h = hashlib.sha256(CODE_VERSION.encode())
    h.update(_code_hash().encode())
    for f in sorted(Path(x) for x in files):
        h.update(f.name.encode())
        h.update(sha256_file(f).encode() if f.exists() else b"missing")
    for e in extra:
        h.update(e.encode())
    return h.hexdigest()[:16]


# --- CSV in --------------------------------------------------------------------------------------


def read_csv_rows(path: Path) -> list[dict[str, str | None]]:
    """UTF-8 (BOM tolerated) CSV -> list of dicts, empty strings -> None."""
    with open(path, encoding="utf-8-sig", newline="") as f:
        return [
            {k.strip(): (v if v not in ("", None) else None) for k, v in row.items() if k}
            for row in csv.DictReader(f)
        ]


# --- Parquet out ---------------------------------------------------------------------------------


def write_parquet(
    table: pa.Table,
    path: Path,
    sort_by: list[str] | None = None,
    metadata: dict[bytes, bytes] | None = None,
) -> Path:
    """Atomic, deterministic Parquet write (sorted rows, fixed codec and row groups)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if sort_by and table.num_rows:
        table = table.sort_by([(c, "ascending") for c in sort_by])
    if metadata:
        table = table.replace_schema_metadata({**(table.schema.metadata or {}), **metadata})
    tmp = path.with_suffix(path.suffix + ".tmp")
    pq.write_table(
        table,
        tmp,
        compression="zstd",
        row_group_size=64_000,
        write_statistics=True,
        use_dictionary=True,
    )
    os.replace(tmp, path)
    return path


def geo_metadata(crs_projjson: dict | None, geometry_types: list[str]) -> dict[bytes, bytes]:
    col: dict = {"encoding": "WKB", "geometry_types": geometry_types}
    if crs_projjson is not None:
        col["crs"] = crs_projjson
    meta = {"version": "1.1.0", "primary_column": "geometry", "columns": {"geometry": col}}
    return {b"geo": json.dumps(meta).encode()}


def read_parquet(path: Path) -> pa.Table | None:
    return pq.read_table(path) if path.exists() else None


# --- manifests -----------------------------------------------------------------------------------


def manifest_path(out_dir: Path, stage: str) -> Path:
    return out_dir / f"_manifest_{stage}.json"


def up_to_date(out_dir: Path, stage: str, fp: str, outputs: list[Path]) -> bool:
    m = manifest_path(out_dir, stage)
    if not m.exists() or not all(o.exists() for o in outputs):
        return False
    return json.loads(m.read_text(encoding="utf-8")).get("fingerprint") == fp


def write_manifest(
    out_dir: Path, stage: str, fp: str, counts: dict, started: datetime, **extra
) -> Path:
    m = manifest_path(out_dir, stage)
    m.parent.mkdir(parents=True, exist_ok=True)
    body = {
        "stage": stage,
        "code_version": CODE_VERSION,
        "fingerprint": fp,
        "status": "ok",
        "started_at": started.isoformat(),
        "finished_at": datetime.now(UTC).isoformat(),
        "row_counts": counts,
        **extra,
    }
    m.write_text(json.dumps(body, indent=2, default=str), encoding="utf-8")
    return m


# --- HTTP ----------------------------------------------------------------------------------------


class HttpError(RuntimeError):
    def __init__(self, msg: str, status: int | None = None):
        super().__init__(msg)
        self.status = status


_RETRY_STATUS = {429, 500, 502, 503, 504}
_last_call: dict[str, float] = {}


def http_get(
    url: str,
    params: dict | None = None,
    *,
    timeout: float = 60,
    max_retries: int = 6,
    rate_per_s: float = 2.0,
    dest: Path | None = None,
) -> bytes | None:
    """GET with rate limit, exponential backoff + jitter and Retry-After [spec 8].

    With ``dest`` the body is streamed to ``dest`` (via ``.part``) and ``None`` is returned.
    """
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    host = urllib.parse.urlparse(url).netloc
    for attempt in range(max_retries + 1):
        wait = (1.0 / rate_per_s) - (time.monotonic() - _last_call.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        _last_call[host] = time.monotonic()
        req = urllib.request.Request(full, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                if dest is None:
                    return r.read()
                dest.parent.mkdir(parents=True, exist_ok=True)
                part = dest.with_suffix(dest.suffix + ".part")
                with open(part, "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                os.replace(part, dest)
                return None
        except urllib.error.HTTPError as e:
            if e.code not in _RETRY_STATUS or attempt == max_retries:
                raise HttpError(f"HTTP {e.code} for {url}", e.code) from e
            delay = float(e.headers.get("Retry-After") or 0) or min(120, 2 * 2**attempt)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == max_retries:
                raise HttpError(f"{type(e).__name__} for {url}: {e}") from e
            delay = min(120, 2 * 2**attempt)
        time.sleep(random.uniform(0, delay))
        log.info("retry %d for %s", attempt + 1, url)
    raise HttpError(f"giving up on {url}")


def cached_json(cache_dir: Path, url: str, params: dict, **kw) -> tuple[dict, str]:
    """GET a JSON body through a content cache keyed by URL + sorted params. Returns (body, key)."""
    key = short_hash(url, json.dumps(params, sort_keys=True), n=24)
    path = cache_dir / f"{key}.json.gz"
    if path.exists():
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f), key
    body = json.loads(http_get(url, params, **kw))
    if isinstance(body, dict) and "error" in body:  # ArcGIS reports errors with HTTP 200
        code = body["error"].get("code")
        raise HttpError(f"ArcGIS error {code}: {body['error'].get('message')}", code)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(body, f)
    os.replace(tmp, path)
    return body, key

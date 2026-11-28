"""DuckDB connection + read-only views over curated Parquet, and the lookup helpers.

Implements the storage layer of ARCHITECTURE section 3 and the lookups used by stages 2-4
[P2.1, P3.1, P3.5, P4.1-P4.2, D3-D8]. Spatial filters run in two steps: a cheap ``lon/lat BETWEEN``
bounding-box prefilter, then ``ST_*`` in a metric CRS (EPSG:3035) on the survivors.
Argument and return conventions are documented in ``docs/tables.md``.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
from shapely.geometry.base import BaseGeometry

log = logging.getLogger(__name__)

METRIC_CRS = "EPSG:3035"
M_PER_DEG_LAT = 111_320.0
FOOTPRINT_MARGIN_M = 500.0  # deposits: extra prefilter margin so large footprints are not missed

# view name -> (path relative to data_dir/curated, hive partitioned)
VIEWS: dict[str, tuple[str, bool]] = {
    "tachograph": ("tachograph/day=*/*.parquet", True),  # D3
    "toll": ("toll/day=*/*.parquet", True),  # D4
    "sumal_permits": ("sumal_permits.parquet", False),  # D5
    "deposits": ("deposits.parquet", False),  # D6
    "vehicles": ("vehicles.parquet", False),  # D8
    "borders": ("borders.parquet", False),  # D7 national boundary
    "border_crossings": ("border_crossings.parquet", False),  # D7 road border crossings
}

BBox = tuple[float, float, float, float]  # (minlon, minlat, maxlon, maxlat), WGS84


def connect(data_dir: Path) -> duckdb.DuckDBPyConnection:
    """In-memory DuckDB with ``spatial`` loaded and read-only views over ``data_dir/curated``.

    Views whose Parquet files are missing are skipped with a warning.
    """
    con = duckdb.connect()
    con.execute("INSTALL spatial; LOAD spatial; SET TimeZone='UTC'")
    curated = Path(data_dir) / "curated"
    for name, (rel, hive) in VIEWS.items():
        pattern = (curated / rel).as_posix()
        if not any(curated.glob(rel)):
            log.warning("view %r skipped: no files match %s", name, pattern)
            continue
        con.execute(
            f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{pattern}', "
            f"hive_partitioning={'true' if hive else 'false'})"
        )
    return con


# --- helpers -----------------------------------------------------------------------------------


def _utc(t: datetime) -> datetime:
    """Naive datetimes are taken as UTC; aware ones are converted to naive UTC."""
    return t.astimezone(UTC).replace(tzinfo=None) if t.tzinfo else t


def _need(con: duckdb.DuckDBPyConnection, view: str) -> None:
    rows = con.execute("SELECT 1 FROM duckdb_views() WHERE view_name = ?", [view]).fetchall()
    if not rows:
        raise LookupError(f"view {view!r} is not available (no curated data loaded)")


def _query(con: duckdb.DuckDBPyConnection, sql: str, params: list) -> pa.Table:
    return con.sql(sql, params=params).to_arrow_table()


def _bbox_deg(geom: BaseGeometry, radius_m: float) -> BBox:
    """Geometry bounds grown by ``radius_m``, in degrees (cheap prefilter, slightly generous)."""
    minx, miny, maxx, maxy = geom.bounds
    dlat = radius_m / M_PER_DEG_LAT
    worst_lat = max(abs(miny), abs(maxy))
    dlon = radius_m / (M_PER_DEG_LAT * max(math.cos(math.radians(worst_lat)), 0.01))
    return minx - dlon, miny - dlat, maxx + dlon, maxy + dlat


def _metric(expr: str) -> str:
    return f"ST_Transform({expr}, 'EPSG:4326', '{METRIC_CRS}', always_xy := true)"


# --- lookups -----------------------------------------------------------------------------------


def permits_near(
    con: duckdb.DuckDBPyConnection,
    geom: BaseGeometry,
    radius_m: float,
    t_from: datetime,
    t_to: datetime,
) -> pa.Table:
    """SUMAL permits [D5] within ``radius_m`` m of ``geom`` in ``[t_from, t_to]`` [P2.1-P2.2].

    Columns: permit_id, emitted_at, lon, lat, volume_m3, species, holder, vehicle_id, distance_m
    (distance from the permit point to ``geom``; 0 if inside). Ordered by distance_m.
    """
    _need(con, "sumal_permits")
    x0, y0, x1, y1 = _bbox_deg(geom, radius_m)
    sql = f"""
        WITH g AS (SELECT {_metric("ST_GeomFromText(?)")} AS g),
        cand AS (
            SELECT * FROM sumal_permits
            WHERE lon BETWEEN ? AND ? AND lat BETWEEN ? AND ? AND emitted_at BETWEEN ? AND ?
        )
        SELECT permit_id, emitted_at, lon, lat, volume_m3, species, holder, vehicle_id,
               ST_Distance({_metric("ST_Point(lon, lat)")}, g.g) AS distance_m
        FROM cand, g
        WHERE ST_Distance({_metric("ST_Point(lon, lat)")}, g.g) <= ?
        ORDER BY distance_m, permit_id
    """
    return _query(con, sql, [geom.wkt, x0, x1, y0, y1, _utc(t_from), _utc(t_to), radius_m])


def tacho_points_in(
    con: duckdb.DuckDBPyConnection,
    bbox: BBox,
    t_from: datetime,
    t_to: datetime,
    vehicle_id: str | None = None,
) -> pa.Table:
    """Tachograph points [D3] in ``bbox`` = (minlon, minlat, maxlon, maxlat) and ``[t_from, t_to]``.

    Optionally restricted to one ``vehicle_id``. Columns: vehicle_id, ts, lon, lat, speed_kmh,
    heading, driver_card_id, activity. Ordered by (vehicle_id, ts). The ``day`` partition is used
    for file pruning.
    """
    _need(con, "tachograph")
    minlon, minlat, maxlon, maxlat = bbox
    t0, t1 = _utc(t_from), _utc(t_to)
    sql = """
        SELECT vehicle_id, ts, lon, lat, speed_kmh, heading, driver_card_id, activity
        FROM tachograph
        WHERE day BETWEEN ?::DATE AND ?::DATE AND ts BETWEEN ? AND ?
          AND lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?
    """
    params: list = [t0, t1, t0, t1, minlon, maxlon, minlat, maxlat]
    if vehicle_id is not None:
        sql += " AND vehicle_id = ?"
        params.append(vehicle_id)
    return _query(con, sql + " ORDER BY vehicle_id, ts", params)


def toll_passages(
    con: duckdb.DuckDBPyConnection, vehicle_id: str, t_from: datetime, t_to: datetime
) -> pa.Table:
    """Toll passages [D4] of one vehicle in ``[t_from, t_to]`` [P3.5].

    Columns: vehicle_id, plate, gantry_id, gantry_lon, gantry_lat, ts, road, direction.
    Ordered by ts.
    """
    _need(con, "toll")
    t0, t1 = _utc(t_from), _utc(t_to)
    sql = """
        SELECT vehicle_id, plate, gantry_id, gantry_lon, gantry_lat, ts, road, direction
        FROM toll
        WHERE vehicle_id = ? AND day BETWEEN ?::DATE AND ?::DATE AND ts BETWEEN ? AND ?
        ORDER BY ts
    """
    return _query(con, sql, [vehicle_id, t0, t1, t0, t1])


def deposits_near(con: duckdb.DuckDBPyConnection, geom: BaseGeometry, radius_m: float) -> pa.Table:
    """Deposits [D6] within ``radius_m`` metres of ``geom`` [P4.1].

    Distance is measured to the footprint polygon when there is one, else to the deposit point.
    ``footprint`` is cast to GEOMETRY because an all-NULL column is read back as BLOB.
    Columns: deposit_id, name, lon, lat, footprint_wkt (nullable), registered, source,
    confidence, distance_m. Ordered by distance_m.
    """
    _need(con, "deposits")
    x0, y0, x1, y1 = _bbox_deg(geom, radius_m + FOOTPRINT_MARGIN_M)
    sql = f"""
        WITH g AS (SELECT {_metric("ST_GeomFromText(?)")} AS g),
        cand AS (
            SELECT * FROM deposits WHERE lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?
        ),
        d AS (
            SELECT cand.*, ST_Distance(
                {_metric("COALESCE(footprint::GEOMETRY, ST_Point(lon, lat))")}, g.g) AS distance_m
            FROM cand, g
        )
        SELECT deposit_id, name, lon, lat, ST_AsText(footprint::GEOMETRY) AS footprint_wkt,
               registered, source, confidence, distance_m
        FROM d WHERE distance_m <= ?
        ORDER BY distance_m, deposit_id
    """
    return _query(con, sql, [geom.wkt, x0, x1, y0, y1, radius_m])


def vehicle_info(con: duckdb.DuckDBPyConnection, vehicle_ids: Sequence[str]) -> pa.Table:
    """Registry rows [D8] for the given vehicle ids (unknown ids are simply absent).

    Columns: vehicle_id, plate, class, capacity_m3, country. Ordered by vehicle_id.
    """
    _need(con, "vehicles")
    sql = """
        SELECT vehicle_id, plate, "class", capacity_m3, country
        FROM vehicles WHERE list_contains(?::VARCHAR[], vehicle_id) ORDER BY vehicle_id
    """
    return _query(con, sql, [list(vehicle_ids)])


def border_crossings_near(
    con: duckdb.DuckDBPyConnection, geom: BaseGeometry, radius_m: float
) -> pa.Table:
    """Road border crossings [D7] within ``radius_m`` metres of ``geom`` [P4.1, P4.2].

    Columns: crossing_id, name, lon, lat, distance_m. Ordered by (distance_m, crossing_id).
    """
    _need(con, "border_crossings")
    x0, y0, x1, y1 = _bbox_deg(geom, radius_m)
    sql = f"""
        WITH g AS (SELECT {_metric("ST_GeomFromText(?)")} AS g),
        cand AS (
            SELECT * FROM border_crossings WHERE lon BETWEEN ? AND ? AND lat BETWEEN ? AND ?
        ),
        d AS (
            SELECT cand.*, ST_Distance({_metric("ST_Point(lon, lat)")}, g.g) AS distance_m
            FROM cand, g
        )
        SELECT crossing_id, name, lon, lat, distance_m
        FROM d WHERE distance_m <= ?
        ORDER BY distance_m, crossing_id
    """
    return _query(con, sql, [geom.wkt, x0, x1, y0, y1, radius_m])


def border_geometry(con: duckdb.DuckDBPyConnection) -> pa.Table:
    """National boundary rows [D7] used for border-crossing detection [P4.2].

    ``geom`` may be a (multi)polygon (the country area; its boundary is the border line) or a
    (multi)linestring (the border line itself). Columns: border_id, name, geom_wkt (WGS84).
    Ordered by border_id.
    """
    _need(con, "borders")
    sql = """
        SELECT border_id, name, ST_AsText(geom::GEOMETRY) AS geom_wkt
        FROM borders WHERE geom IS NOT NULL ORDER BY border_id
    """
    return _query(con, sql, [])

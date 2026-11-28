"""CSV ingest and lookup store tests [D3-D8]."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

import pytest
from shapely.geometry import Point
from typer.testing import CliRunner

from forestguard.cli import app
from forestguard.ingest.convert import KINDS, convert_csv, curated_dest, pseudonymise
from forestguard.store import duck

FIXTURES = Path(__file__).parent / "fixtures" / "csv"

# kind -> (rows in, rows ok)
EXPECTED = {
    "tachograph": (21, 16),
    "toll": (12, 8),
    "sumal": (10, 6),
    "deposits": (8, 5),
    "vehicles": (10, 6),
}


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory) -> Path:
    d = tmp_path_factory.mktemp("data")
    for kind in KINDS:
        convert_csv(FIXTURES / f"{kind}.csv", curated_dest(d, kind), kind)
    return d


@pytest.fixture(scope="module")
def con(data_dir):
    return duck.connect(data_dir)


def col(table, name):
    return table.column(name).to_pylist()


@pytest.mark.parametrize("kind", list(KINDS))
def test_convert_counts_and_rejects(tmp_path, kind):
    rep = convert_csv(FIXTURES / f"{kind}.csv", curated_dest(tmp_path, kind), kind)
    n_in, n_ok = EXPECTED[kind]
    assert (rep.rows_in, rep.rows_ok, rep.rows_rejected) == (n_in, n_ok, n_in - n_ok)
    with open(rep.rejects_path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == rep.rows_rejected
    assert all(r["reject_reason"] for r in rows)


def test_convert_unknown_kind_and_missing_column(tmp_path):
    with pytest.raises(ValueError, match="unknown kind"):
        convert_csv(FIXTURES / "toll.csv", tmp_path / "x", "nope")
    bad = tmp_path / "bad.csv"
    bad.write_text("vehicle_id,ts\nV1,2025-01-01\n")
    with pytest.raises(ValueError, match="missing required column"):
        convert_csv(bad, tmp_path / "t", "tachograph")


def test_tachograph_partitions_sorted_and_types(data_dir, con):
    root = data_dir / "curated" / "tachograph"
    assert sorted(p.parent.name for p in root.glob("day=*/*.parquet")) == [
        "day=2025-06-01",
        "day=2025-06-02",
    ]
    types = dict(
        con.execute("SELECT column_name, column_type FROM (DESCRIBE tachograph)").fetchall()
    )
    assert types["ts"] == "TIMESTAMP" and types["lon"] == "DOUBLE" and types["day"] == "DATE"
    for day in ("2025-06-01", "2025-06-02"):
        rows = con.execute(
            f"SELECT vehicle_id, ts FROM read_parquet('{root.as_posix()}/day={day}/*.parquet')"
        ).fetchall()
        assert len(rows) == 8 and rows == sorted(rows)  # sorted by (vehicle_id, ts)
    # the +02:00 timestamp is normalised to UTC and partitioned by its UTC day
    assert con.execute(
        "SELECT day::VARCHAR FROM tachograph WHERE vehicle_id='V001' AND ts='2025-06-02 04:00:00'"
    ).fetchone() == ("2025-06-02",)


def test_toll_partitions(con):
    assert con.execute(
        "SELECT day::VARCHAR, count(*) FROM toll GROUP BY 1 ORDER BY 1"
    ).fetchall() == [
        ("2025-06-01", 2),
        ("2025-06-02", 6),
    ]


def test_sumal_geoparquet_and_pseudonymisation(data_dir, con):
    path = (data_dir / "curated" / "sumal_permits.parquet").as_posix()
    n_geo = con.execute(f"SELECT count(*) FROM parquet_kv_metadata('{path}') WHERE key='geo'")
    assert n_geo.fetchone()[0] == 1
    assert con.execute(
        "SELECT ST_AsText(geom) FROM sumal_permits WHERE permit_id='AV001'"
    ).fetchone() == ("POINT (24 47.7)",)
    rows = {
        r[0]: r[1:]
        for r in con.execute(
            "SELECT permit_id, holder, vehicle_id, volume_m3 FROM sumal_permits"
        ).fetchall()
    }
    # raw personal data never reaches the curated file
    assert "SC Padure SRL" not in rows["AV001"] and "MM01ABC" not in rows["AV001"]
    assert rows["AV001"][0] == rows["AV002"][0] == rows["AV006"][0]  # same holder, same hash
    assert rows["AV001"][1] == rows["AV002"][1] == pseudonymise("MM01ABC")  # plate normalised
    assert rows["AV004"][1] is None and rows["AV005"][2] is None


def test_deposits_types(con):
    rows = {
        r[0]: r[1:]
        for r in con.execute(
            "SELECT deposit_id, registered, source, confidence, footprint IS NOT NULL FROM deposits"
        ).fetchall()
    }
    assert sorted(rows) == ["D1", "D2", "D3", "D4", "D5"]
    assert rows["D1"] == (True, "flypix", 0.95, True)
    assert rows["D4"] == (False, "flypix", None, False)  # bad footprint / confidence -> NULL
    assert rows["D5"][:2] == (True, "flypix")  # 'yes', default source


def test_vehicles_class_normalised(con):
    row = con.execute("SELECT \"class\" FROM vehicles WHERE vehicle_id='V005'").fetchone()
    assert row == ("log_truck",)


def test_missing_files_skip_views(tmp_path, caplog):
    c = duck.connect(tmp_path)
    assert c.execute("SELECT count(*) FROM duckdb_views() WHERE NOT internal").fetchone() == (0,)
    assert "skipped" in caplog.text
    with pytest.raises(LookupError):
        duck.vehicle_info(c, ["V001"])


# --- lookups ---------------------------------------------------------------------------------


def test_permits_near(con):
    centre = Point(24.0, 47.7)
    t0, t1 = datetime(2025, 5, 1), datetime(2025, 6, 30)
    assert col(duck.permits_near(con, centre, 500, t0, t1), "permit_id") == ["AV001"]
    res = duck.permits_near(con, centre, 1500, t0, t1)
    assert col(res, "permit_id") == ["AV001", "AV002"]
    assert res.column("distance_m")[0].as_py() == pytest.approx(0, abs=1e-6)
    assert 800 < res.column("distance_m")[1].as_py() < 1100
    assert res.column_names == [
        "permit_id", "emitted_at", "lon", "lat", "volume_m3", "species", "holder", "vehicle_id",
        "distance_m",
    ]  # fmt: skip
    # time window
    late = duck.permits_near(con, centre, 1500, datetime(2025, 5, 21), t1)
    assert col(late, "permit_id") == ["AV002"]
    old = duck.permits_near(con, Point(24.2, 47.73), 100, datetime(2025, 1, 1), t1)
    assert col(old, "permit_id") == ["AV006"]


def test_permits_near_polygon(con):
    zone = Point(24.0, 47.7).buffer(0.002)  # ~150 m polygon around AV001
    res = duck.permits_near(con, zone, 100, datetime(2025, 5, 1), datetime(2025, 6, 30))
    assert col(res, "permit_id") == ["AV001"]


def test_tacho_points_in(con):
    t0, t1 = datetime(2025, 6, 1), datetime(2025, 6, 3)
    bbox = (24.0, 47.69, 24.25, 47.75)
    res = duck.tacho_points_in(con, bbox, t0, t1)
    # V001 x6 (incl. the 04:00Z point on day 2) + V002 at (24.0, 47.7)
    assert res.num_rows == 7
    assert sorted(set(col(res, "vehicle_id"))) == ["V001", "V002"]
    assert res.column_names[:4] == ["vehicle_id", "ts", "lon", "lat"]
    assert col(duck.tacho_points_in(con, bbox, t0, t1, vehicle_id="V002"), "vehicle_id") == ["V002"]
    day2 = duck.tacho_points_in(con, (22, 46, 26, 48), datetime(2025, 6, 2), datetime(2025, 6, 3))
    assert day2.num_rows == 8
    # timezone-aware bounds are converted to UTC (06:00+02:00 == 04:00Z)
    aware = datetime.fromisoformat("2025-06-02T06:00:00+02:00")
    assert duck.tacho_points_in(con, (24.0, 47.7, 24.3, 47.8), aware, aware, "V001").num_rows == 1


def test_toll_passages(con):
    res = duck.toll_passages(con, "V001", datetime(2025, 6, 1), datetime(2025, 6, 3))
    assert col(res, "gantry_id") == ["G1", "G2", "G3"]
    res = duck.toll_passages(con, "V001", datetime(2025, 6, 1, 10), datetime(2025, 6, 1, 13))
    assert col(res, "gantry_id") == ["G2"]
    assert duck.toll_passages(con, "V999", datetime(2025, 6, 1), datetime(2025, 6, 3)).num_rows == 0


def test_deposits_near(con):
    res = duck.deposits_near(con, Point(24.2, 47.73), 150)
    assert col(res, "deposit_id") == ["D3"] and col(res, "registered") == [False]
    # D1 has a footprint: ~70 m east of its edge is within 150 m of the polygon, not of its point
    res = duck.deposits_near(con, Point(24.4325, 47.71), 150)
    assert col(res, "deposit_id") == ["D1"]
    assert res.column("footprint_wkt")[0].as_py().startswith("POLYGON")
    assert duck.deposits_near(con, Point(20.0, 45.0), 150).num_rows == 0


def test_vehicle_info(con):
    res = duck.vehicle_info(con, ["V002", "V001", "V999"])
    assert col(res, "vehicle_id") == ["V001", "V002"]
    assert res.column_names == ["vehicle_id", "plate", "class", "capacity_m3", "country"]
    assert duck.vehicle_info(con, []).num_rows == 0


def test_cli_ingest(tmp_path):
    runner = CliRunner()
    out = runner.invoke(app, ["ingest", "--all", str(FIXTURES), "--data-dir", str(tmp_path)])
    assert out.exit_code == 0, out.output
    assert (tmp_path / "curated" / "deposits.parquet").exists()
    assert len(list((tmp_path / "curated" / "toll").glob("day=*"))) == 2
    one = runner.invoke(
        app,
        ["ingest", "--kind", "vehicles", "--src", str(FIXTURES / "vehicles.csv"),
         "--data-dir", str(tmp_path)],
    )  # fmt: skip
    assert one.exit_code == 0 and "6 ok" in one.output
    assert runner.invoke(app, ["ingest"]).exit_code == 2

import argparse
import csv
import os
import sqlite3

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GPKG_PATH = os.path.join(BASE_DIR, "data", "processed", "active_forest_grid_100m_strict_RO.gpkg")
OUT_DIR = os.path.join(BASE_DIR, "data", "processed", "comparisons")


def ensure_alerts_table(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS forest_change_alerts (
            cell_id TEXT NOT NULL,
            snap_from TEXT NOT NULL,
            snap_to TEXT NOT NULL,
            ndvi_from REAL,
            ndvi_to REAL,
            delta_ndvi REAL,
            nbr_from REAL,
            nbr_to REAL,
            delta_nbr REAL,
            alert_level TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (cell_id, snap_from, snap_to)
        );
        CREATE INDEX IF NOT EXISTS idx_alerts_pair ON forest_change_alerts(snap_from, snap_to, alert_level);
    """)
    conn.commit()


def compare_two_snapshots(
    snap_from: str,
    snap_to: str,
    ndvi_drop_threshold: float = -0.15,
    nbr_drop_threshold: float = -0.15,
    only_direct_sentinel: bool = True,
    export_csv: bool = True,
):
    if not os.path.exists(GPKG_PATH):
        raise FileNotFoundError(f"Nu gasesc GeoPackage-ul: {GPKG_PATH}")

    conn = sqlite3.connect(GPKG_PATH)
    ensure_alerts_table(conn)
    cur = conn.cursor()

    source_filter = ""
    params = [snap_from, snap_to]
    if only_direct_sentinel:
        source_filter = "AND a.data_source = 'SENTINEL2_SCL' AND b.data_source = 'SENTINEL2_SCL'"

    query = f"""
        SELECT
            a.cell_id,
            a.ndvi AS ndvi_from,
            b.ndvi AS ndvi_to,
            ROUND(b.ndvi - a.ndvi, 4) AS delta_ndvi,
            a.nbr AS nbr_from,
            b.nbr AS nbr_to,
            ROUND(b.nbr - a.nbr, 4) AS delta_nbr
        FROM forest_monitoring_snapshots a
        INNER JOIN forest_monitoring_snapshots b
            ON a.cell_id = b.cell_id
        WHERE a.snapshot_label = ?
          AND b.snapshot_label = ?
          AND a.ndvi IS NOT NULL
          AND b.ndvi IS NOT NULL
          AND a.nbr IS NOT NULL
          AND b.nbr IS NOT NULL
          {source_filter}
    """

    rows = cur.execute(query, params).fetchall()
    print(f"Celule comparate ({snap_from} -> {snap_to}): {len(rows):,}")

    # Stergem eventualele alerte vechi pentru aceeasi pereche de snapshot-uri inainte de recalculare
    cur.execute(
        "DELETE FROM forest_change_alerts WHERE snap_from = ? AND snap_to = ?",
        (snap_from, snap_to),
    )

    alerts_batch = []
    high_count = 0
    moderate_count = 0

    for cell_id, ndvi_f, ndvi_t, d_ndvi, nbr_f, nbr_t, d_nbr in rows:
        # Scadere puternica si simultana pe NDVI si NBR + valoare finala scazuta (sol/taiere expusa)
        if d_ndvi <= (ndvi_drop_threshold - 0.10) and d_nbr <= (nbr_drop_threshold - 0.10) and ndvi_t < 0.45:
            level = "RIDICAT_DEFRISARE_POSIBILA"
            high_count += 1
            alerts_batch.append(
                (cell_id, snap_from, snap_to, ndvi_f, ndvi_t, d_ndvi, nbr_f, nbr_t, d_nbr, level)
            )
        elif d_ndvi <= ndvi_drop_threshold and d_nbr <= nbr_drop_threshold:
            level = "MODERAT_SCADERE_SEMNIFICATIVA"
            moderate_count += 1
            alerts_batch.append(
                (cell_id, snap_from, snap_to, ndvi_f, ndvi_t, d_ndvi, nbr_f, nbr_t, d_nbr, level)
            )

        if len(alerts_batch) >= 50000:
            cur.executemany(
                """
                INSERT INTO forest_change_alerts
                (cell_id, snap_from, snap_to, ndvi_from, ndvi_to, delta_ndvi, nbr_from, nbr_to, delta_nbr, alert_level)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                alerts_batch,
            )
            conn.commit()
            alerts_batch.clear()

    if alerts_batch:
        cur.executemany(
            """
            INSERT INTO forest_change_alerts
            (cell_id, snap_from, snap_to, ndvi_from, ndvi_to, delta_ndvi, nbr_from, nbr_to, delta_nbr, alert_level)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            alerts_batch,
        )
        conn.commit()

    print(f"Alerte RIDICAT: {high_count:,} celule (~{high_count * 1.0:,.1f} ha)")
    print(f"Alerte MODERAT: {moderate_count:,} celule (~{moderate_count * 1.0:,.1f} ha)")

    if export_csv:
        os.makedirs(OUT_DIR, exist_ok=True)
        csv_path = os.path.join(OUT_DIR, f"alerts_{snap_from}_to_{snap_to}.csv")
        top_rows = cur.execute(
            """
            SELECT cell_id, snap_from, snap_to, ndvi_from, ndvi_to, delta_ndvi, nbr_from, nbr_to, delta_nbr, alert_level
            FROM forest_change_alerts
            WHERE snap_from = ? AND snap_to = ?
            ORDER BY delta_ndvi ASC, delta_nbr ASC
            """,
            (snap_from, snap_to),
        ).fetchall()

        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "cell_id", "snap_from", "snap_to",
                "ndvi_from", "ndvi_to", "delta_ndvi",
                "nbr_from", "nbr_to", "delta_nbr", "alert_level"
            ])
            writer.writerows(top_rows)
        print(f"Export CSV salvat in: {csv_path}")

    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Comparare snapshot-uri NDVI/NBR pentru detectia scaderilor forestiere")
    parser.add_argument("--from-snap", default="2026_05_MAI", help="Eticheta snapshot initial")
    parser.add_argument("--to-snap", default="2026_06_IUNIE", help="Eticheta snapshot nou")
    parser.add_argument("--ndvi-thresh", type=float, default=-0.15, help="Prag scadere delta_NDVI (ex. -0.15)")
    parser.add_argument("--nbr-thresh", type=float, default=-0.15, help="Prag scadere delta_NBR (ex. -0.15)")
    parser.add_argument("--include-gap-filled", action="store_true", help="Include si celulele completate din istoric/baseline")
    parser.add_argument("--no-csv", action="store_true", help="Nu exporta fisier CSV")
    args = parser.parse_args()

    compare_two_snapshots(
        snap_from=args.from_snap,
        snap_to=args.to_snap,
        ndvi_drop_threshold=args.ndvi_thresh,
        nbr_drop_threshold=args.nbr_thresh,
        only_direct_sentinel=not args.include_gap_filled,
        export_csv=not args.no_csv,
    )
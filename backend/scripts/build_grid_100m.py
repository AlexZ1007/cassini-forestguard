import json
import os
import sqlite3
import struct
import numpy as np
import rasterio
from rasterio.features import geometry_mask
from rasterio.warp import transform, transform_geom
from rasterio.windows import Window
from shapely.geometry import shape

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW_MOZAIC = os.path.join(BASE_DIR, "data", "raw", "mozaic_clms_2024_strict_RO.tif")
RAW_BORDER = os.path.join(BASE_DIR, "data", "raw", "active_forest_grid_strict_RO.geojson")
OUT_GRID_100M = os.path.join(BASE_DIR, "data", "processed", "active_forest_grid_100m_strict_RO.gpkg")

PRAG_PADURE_PCT = 30
LAYER_NAME = "active_forest_grid_100m"


def create_gpkg_schema(db_path: str):
    if os.path.exists(db_path):
        os.remove(db_path)

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    cur.execute("PRAGMA application_id = 0x47504B47;")
    cur.execute("PRAGMA user_version = 10200;")
    cur.execute("PRAGMA journal_mode = WAL;")
    cur.execute("PRAGMA synchronous = NORMAL;")

    cur.executescript(f"""
        CREATE TABLE gpkg_spatial_ref_sys (
            srs_name TEXT NOT NULL,
            srs_id INTEGER NOT NULL PRIMARY KEY,
            organization TEXT NOT NULL,
            organization_coordsys_id INTEGER NOT NULL,
            definition TEXT NOT NULL,
            description TEXT
        );

        INSERT INTO gpkg_spatial_ref_sys VALUES
            ('Undefined cartesian SRS', -1, 'NONE', -1, 'undefined', 'undefined cartesian coordinate reference system'),
            ('Undefined geographic SRS', 0, 'NONE', 0, 'undefined', 'undefined geographic coordinate reference system'),
            ('WGS 84 geodetic', 4326, 'EPSG', 4326,
             'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]',
             'longitude/latitude coordinates in decimal degrees on the WGS 84 spheroid');

        CREATE TABLE gpkg_contents (
            table_name TEXT NOT NULL PRIMARY KEY,
            data_type TEXT NOT NULL,
            identifier TEXT UNIQUE,
            description TEXT DEFAULT '',
            last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            min_x DOUBLE,
            min_y DOUBLE,
            max_x DOUBLE,
            max_y DOUBLE,
            srs_id INTEGER,
            CONSTRAINT fk_gc_r_srs_id FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
        );

        CREATE TABLE gpkg_geometry_columns (
            table_name TEXT NOT NULL,
            column_name TEXT NOT NULL,
            geometry_type_name TEXT NOT NULL,
            srs_id INTEGER NOT NULL,
            z TINYINT NOT NULL,
            m TINYINT NOT NULL,
            CONSTRAINT pk_geom_cols PRIMARY KEY (table_name, column_name),
            CONSTRAINT fk_gc_tn FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name),
            CONSTRAINT fk_gc_srs FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
        );

        CREATE TABLE gpkg_extensions (
            table_name TEXT,
            column_name TEXT,
            extension_name TEXT NOT NULL,
            definition TEXT NOT NULL,
            scope TEXT NOT NULL,
            CONSTRAINT ge_tce UNIQUE (table_name, column_name, extension_name)
        );

        CREATE TABLE {LAYER_NAME} (
            fid INTEGER PRIMARY KEY AUTOINCREMENT,
            geom BLOB,
            cell_id TEXT,
            forest_pct INTEGER,
            categorie TEXT,
            area_ha REAL
        );

        CREATE VIRTUAL TABLE rtree_{LAYER_NAME}_geom USING rtree(id, minx, maxx, miny, maxy);

        INSERT INTO gpkg_contents (table_name, data_type, identifier, srs_id)
        VALUES ('{LAYER_NAME}', 'features', '{LAYER_NAME}', 4326);

        INSERT INTO gpkg_geometry_columns (table_name, column_name, geometry_type_name, srs_id, z, m)
        VALUES ('{LAYER_NAME}', 'geom', 'POLYGON', 4326, 0, 0);

        INSERT INTO gpkg_extensions VALUES
            ('{LAYER_NAME}', 'geom', 'gpkg_rtree_index', 'http://www.geopackage.org/spec120/#extension_rtree', 'write-only');
    """)
    conn.commit()
    return conn


def make_gpkg_polygon_blob(minx: float, miny: float, maxx: float, maxy: float) -> bytes:
    gp_header = struct.pack("<2sBBi", b"GP", 0, 1, 4326)
    wkb = struct.pack(
        "<BIII10d",
        1, 3, 1, 5,
        minx, miny,
        maxx, miny,
        maxx, maxy,
        minx, maxy,
        minx, miny,
    )
    return gp_header + wkb


def main():
    os.makedirs(os.path.dirname(OUT_GRID_100M), exist_ok=True)
    print("1. Citesc conturul Romaniei...")
    with open(RAW_BORDER, "r", encoding="utf-8") as f:
        border_fc = json.load(f)

    conn = create_gpkg_schema(OUT_GRID_100M)
    cur = conn.cursor()

    global_minx, global_miny = 180.0, 90.0
    global_maxx, global_maxy = -180.0, -90.0
    total_celule = 0
    fid_counter = 1

    with rasterio.open(RAW_MOZAIC) as src:
        print(f"2. Dimensiune mozaic 100m: {src.width} x {src.height} celule (rezolutie: {abs(src.transform.a)}m)")
        ro_geoms = [
            shape(transform_geom("EPSG:4326", src.crs, feat["geometry"]))
            for feat in border_fc["features"]
        ]

        x0, y0 = src.transform.c, src.transform.f
        px_w, px_h = src.transform.a, src.transform.e
        step_rows = 500

        for row_off in range(0, src.height, step_rows):
            h_chunk = min(step_rows, src.height - row_off)
            win = Window(0, row_off, src.width, h_chunk)
            win_transform = src.window_transform(win)

            in_ro = geometry_mask(
                ro_geoms, out_shape=(h_chunk, src.width), transform=win_transform, invert=True
            )
            if not in_ro.any():
                continue

            band = src.read(1, window=win)
            rows, cols = np.where(in_ro & (band >= PRAG_PADURE_PCT) & (band <= 100))
            if len(rows) == 0:
                continue

            global_rows = rows + row_off
            global_cols = cols

            xmins_m = x0 + global_cols * px_w
            xmaxs_m = x0 + (global_cols + 1) * px_w
            ymaxs_m = y0 + global_rows * px_h
            ymins_m = y0 + (global_rows + 1) * px_h

            lons_all, lats_all = transform(
                src.crs,
                "EPSG:4326",
                np.concatenate([xmins_m, xmaxs_m]),
                np.concatenate([ymins_m, ymaxs_m]),
            )
            n = len(rows)
            lon1, lon2 = lons_all[:n], lons_all[n:]
            lat1, lat2 = lats_all[:n], lats_all[n:]

            pct_vals = band[rows, cols].tolist()
            rows_insert = []
            rtree_insert = []

            for i in range(n):
                x1, x2 = float(lon1[i]), float(lon2[i])
                y1, y2 = float(lat1[i]), float(lat2[i])
                pct = int(pct_vals[i])
                cat = "padure_densa" if pct >= 70 else "padure_medie"
                cid = f"RO_100M_R{int(global_rows[i]):04d}_C{int(global_cols[i]):04d}"
                blob = make_gpkg_polygon_blob(x1, y1, x2, y2)

                rows_insert.append((fid_counter, blob, cid, pct, cat, 1.0))
                rtree_insert.append((fid_counter, x1, x2, y1, y2))
                fid_counter += 1

            cur.executemany(
                f"INSERT INTO {LAYER_NAME} (fid, geom, cell_id, forest_pct, categorie, area_ha) VALUES (?, ?, ?, ?, ?, ?)",
                rows_insert,
            )
            cur.executemany(
                f"INSERT INTO rtree_{LAYER_NAME}_geom (id, minx, maxx, miny, maxy) VALUES (?, ?, ?, ?, ?)",
                rtree_insert,
            )
            conn.commit()

            global_minx = min(global_minx, float(np.min(lon1)))
            global_maxx = max(global_maxx, float(np.max(lon2)))
            global_miny = min(global_miny, float(np.min(lat1)))
            global_maxy = max(global_maxy, float(np.max(lat2)))

            total_celule += n
            print(f"Procesat {row_off + h_chunk}/{src.height} -> Celule active 100x100m: {total_celule:,}")

        cur.execute(
            "UPDATE gpkg_contents SET min_x=?, min_y=?, max_x=?, max_y=? WHERE table_name=?",
            (global_minx, global_miny, global_maxx, global_maxy, LAYER_NAME),
        )
        conn.commit()
        conn.close()

    print(f"\nGATA! Total patratele de 100x100m pe toata Romania: {total_celule:,}")


if __name__ == "__main__":
    main()
import argparse
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta
from io import BytesIO

import numpy as np
import rasterio
import requests
from rasterio.transform import Affine, rowcol
from rasterio.warp import Resampling, reproject, transform_bounds

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Incarcare automata din backend/.env daca exista
ENV_FILE = os.path.join(BASE_DIR, ".env")
if os.path.exists(ENV_FILE):
    with open(ENV_FILE, "r", encoding="utf-8") as _ef:
        for _line in _ef:
            if "=" in _line and not _line.strip().startswith("#"):
                _k, _v = _line.strip().split("=", 1)
                os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

GPKG_PATH = os.path.join(BASE_DIR, "data", "processed", "active_forest_grid_100m_strict_RO.gpkg")
REF_TIF_PATH = os.path.join(BASE_DIR, "data", "raw", "mozaic_clms_2024_strict_RO.tif")
BORDER_GEOJSON = os.path.join(BASE_DIR, "data", "raw", "active_forest_grid_strict_RO.geojson")
OUT_DIR = os.environ.get("FORESTGUARD_SNAPSHOT_DIR") or os.path.join(BASE_DIR, "data", "snapshots")
CACHE_DIR = os.path.join(OUT_DIR, "cache_tiles")

CDSE_CLIENT_ID = os.getenv("CDSE_CLIENT_ID", "PUNE_AICI_CLIENT_ID")
CDSE_CLIENT_SECRET = os.getenv("CDSE_CLIENT_SECRET", "PUNE_AICI_CLIENT_SECRET")

TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
PROCESS_URL = "https://sh.dataspace.copernicus.eu/api/v1/process"

REQUEST_TIMEOUT = 300
MAX_RETRIES = 5
PAUSE_BETWEEN_TILES = 1.0
MAX_CLOUD_COVERAGE = 80

EVALSCRIPT_FOREST_INDICES = """
//VERSION=3
function setup() {
  return {
    input: [{
      bands: ["B04", "B08", "B12", "SCL", "dataMask"],
      units: ["REFLECTANCE", "REFLECTANCE", "REFLECTANCE", "DN", "DN"]
    }],
    output: {
      bands: 2,
      sampleType: "FLOAT32"
    },
    mosaicking: "ORBIT"
  };
}

function isCleanPixel(scl, dataMask) {
  if (dataMask === 0) return false;
  return (scl === 4 || scl === 5 || scl === 7);
}

function evaluatePixel(samples) {
  let sumNdvi = 0.0;
  let sumNbr = 0.0;
  let validCount = 0;

  for (let i = 0; i < samples.length; i++) {
    let s = samples[i];
    if (isCleanPixel(s.SCL, s.dataMask)) {
      let denomNdvi = s.B08 + s.B04;
      let denomNbr = s.B08 + s.B12;
      if (denomNdvi > 0.0001 && denomNbr > 0.0001) {
        sumNdvi += (s.B08 - s.B04) / denomNdvi;
        sumNbr += (s.B08 - s.B12) / denomNbr;
        validCount++;
      }
    }
  }

  if (validCount === 0) {
    return [-9999.0, -9999.0];
  }
  return [sumNdvi / validCount, sumNbr / validCount];
}
"""

_auth = {"token": None, "time": 0.0}


def get_cdse_token(force: bool = False) -> str:
    if force or _auth["token"] is None or time.time() - _auth["time"] > 480:
        resp = requests.post(
            TOKEN_URL,
            data={
                "grant_type": "client_credentials",
                "client_id": CDSE_CLIENT_ID,
                "client_secret": CDSE_CLIENT_SECRET,
            },
            timeout=30,
        )
        resp.raise_for_status()
        _auth["token"] = resp.json()["access_token"]
        _auth["time"] = time.time()
    return _auth["token"]


def fetch_tile_sentinel2(
    bbox_wgs84: list[float],
    date_from: str,
    date_to: str,
    cache_path: str | None = None,
    retries: int = MAX_RETRIES,
    force_download: bool = False,
):
    if cache_path and not force_download and os.path.exists(cache_path):
        z = np.load(cache_path)
        return z["ndvi"], z["nbr"], Affine(*z["tf"]), False

    payload = {
        "input": {
            "bounds": {
                "bbox": bbox_wgs84,
                "properties": {"crs": "http://www.opengis.net/def/crs/OGC/1.3/CRS84"},
            },
            "data": [
                {
                    "type": "sentinel-2-l2a",
                    "dataFilter": {
                        "timeRange": {
                            "from": f"{date_from}T00:00:00Z",
                            "to": f"{date_to}T23:59:59Z",
                        },
                        "maxCloudCoverage": MAX_CLOUD_COVERAGE,
                    },
                }
            ],
        },
        "output": {
            "width": 1000,
            "height": 1000,
            "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}],
        },
        "evalscript": EVALSCRIPT_FOREST_INDICES,
    }

    last_err = None
    for attempt in range(1, retries + 1):
        wait_s = attempt * 5
        try:
            headers = {
                "Authorization": f"Bearer {get_cdse_token()}",
                "Content-Type": "application/json",
                "Accept": "image/tiff",
            }
            resp = requests.post(PROCESS_URL, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)

            if resp.status_code == 401:
                get_cdse_token(force=True)
                wait_s = 1
                raise RuntimeError("401 token expirat, il reinnoiesc")
            if resp.status_code == 429:
                wait_s = int(resp.headers.get("Retry-After", 30))
                raise RuntimeError(f"429 rate limit, astept {wait_s}s")
            if 400 <= resp.status_code < 500:
                raise ValueError(f"Eroare CDSE ({resp.status_code}): {resp.text}")
            if not resp.ok:
                raise RuntimeError(f"Eroare CDSE ({resp.status_code}): {resp.text[:300]}")

            with rasterio.open(BytesIO(resp.content)) as mem_src:
                ndvi = mem_src.read(1)
                nbr = mem_src.read(2)
                src_transform = mem_src.transform

            if cache_path:
                os.makedirs(os.path.dirname(cache_path), exist_ok=True)
                np.savez_compressed(
                    cache_path, ndvi=ndvi, nbr=nbr, tf=np.array(src_transform[:6], dtype=np.float64)
                )
            return ndvi, nbr, src_transform, True

        except ValueError:
            raise
        except Exception as exc:
            last_err = exc
            if attempt < retries:
                print(f"   Reincerc ({attempt}/{retries}) dupa {wait_s}s: {exc}")
                time.sleep(wait_s)
    raise last_err


def tile_bbox(feat: dict) -> list[float]:
    coords = feat["geometry"]["coordinates"]
    is_multi = feat["geometry"]["type"] == "MultiPolygon"
    flat_pts = [
        pt
        for poly in coords
        for ring in (poly if is_multi else [poly])
        for pt in ring
    ]
    lons = [p[0] for p in flat_pts]
    lats = [p[1] for p in flat_pts]
    return [min(lons), min(lats), max(lons), max(lats)]


def project_to_ref(tile_arr, src_tf, ref_transform, ref_crs, ref_h, ref_w):
    out = np.full((ref_h, ref_w), -9999.0, dtype=np.float32)
    reproject(
        source=tile_arr,
        destination=out,
        src_transform=src_tf,
        src_crs="EPSG:4326",
        dst_transform=ref_transform,
        dst_crs=ref_crs,
        src_nodata=-9999.0,
        dst_nodata=-9999.0,
        resampling=Resampling.bilinear,
    )
    return out


def bbox_to_ref_slice(bbox, ref_transform, ref_crs, ref_h, ref_w):
    xmin, ymin, xmax, ymax = transform_bounds("EPSG:4326", ref_crs, *bbox)
    rows, cols = rowcol(ref_transform, [xmin, xmax], [ymax, ymin])
    r0, r1 = max(0, min(rows)), min(ref_h, max(rows) + 1)
    c0, c1 = max(0, min(cols)), min(ref_w, max(cols) + 1)
    return slice(r0, r1), slice(c0, c1)


def ensure_snapshot_table(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS forest_monitoring_snapshots (
            cell_id TEXT NOT NULL,
            snapshot_label TEXT NOT NULL,
            date_from TEXT NOT NULL,
            date_to TEXT NOT NULL,
            ndvi REAL,
            nbr REAL,
            status TEXT,
            data_source TEXT DEFAULT 'SENTINEL2_SCL',
            updated_at TEXT DEFAULT (datetime('now')),
            PRIMARY KEY (cell_id, snapshot_label)
        );
        CREATE INDEX IF NOT EXISTS idx_snap_label ON forest_monitoring_snapshots(snapshot_label);
    """)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(forest_monitoring_snapshots)").fetchall()]
    if "data_source" not in cols:
        conn.execute("ALTER TABLE forest_monitoring_snapshots ADD COLUMN data_source TEXT DEFAULT 'SENTINEL2_SCL'")
    conn.commit()


def select_target_jobs(
    tiles_fc: dict,
    tile_ids_csv: str | None,
    bbox_csv: str | None,
    center_lon: float | None,
    center_lat: float | None,
) -> list[tuple[str, list[float]]]:
    jobs: list[tuple[str, list[float]]] = []
    features = tiles_fc.get("features", [])

    if tile_ids_csv:
        wanted = {t.strip() for t in tile_ids_csv.split(",") if t.strip()}
        for feat in features:
            tid = str(feat["properties"].get("tile_id", ""))
            if tid in wanted:
                jobs.append((tid, tile_bbox(feat)))
        missing = wanted - {j[0] for j in jobs}
        if missing:
            raise ValueError(f"Tile-uri negasite in GeoJSON: {sorted(missing)}")
        return jobs

    if center_lon is not None and center_lat is not None:
        for feat in features:
            tid = str(feat["properties"].get("tile_id", ""))
            b = tile_bbox(feat)  # [minlon, minlat, maxlon, maxlat]
            if b[0] <= center_lon <= b[2] and b[1] <= center_lat <= b[3]:
                jobs.append((tid, b))
        if not jobs:
            raise ValueError(f"Niciun tile nu contine punctul lon={center_lon}, lat={center_lat}.")
        return jobs

    if bbox_csv:
        parts = [float(x.strip()) for x in bbox_csv.split(",")]
        if len(parts) != 4:
            raise ValueError("--bbox trebuie sa aiba 4 valori: minlon,minlat,maxlon,maxlat")
        return [("CUSTOM_BBOX", parts)]

    raise ValueError("Specifica --tiles, --bbox sau --center-lon + --center-lat.")


def patch_snapshot_area(
    snapshot_label: str,
    date_from: str,
    date_to: str,
    tile_ids_csv: str | None = None,
    bbox_csv: str | None = None,
    center_lon: float | None = None,
    center_lat: float | None = None,
    fallback_days: int = 10,
    only_missing: bool = True,
    force_download: bool = False,
    update_gpkg: bool = True,
):
    os.makedirs(OUT_DIR, exist_ok=True)
    cache_sub = os.path.join(CACHE_DIR, snapshot_label)

    with open(BORDER_GEOJSON, "r", encoding="utf-8") as f:
        tiles_fc = json.load(f)

    jobs = select_target_jobs(tiles_fc, tile_ids_csv, bbox_csv, center_lon, center_lat)

    with rasterio.open(REF_TIF_PATH) as ref:
        ref_crs = ref.crs
        ref_transform = ref.transform
        ref_h, ref_w = ref.height, ref.width
        forest_mask_100m = ref.read(1)
        ref_profile = ref.profile.copy()

    out_tif = os.path.join(OUT_DIR, f"sentinel2_forest_{snapshot_label}.tif")
    if os.path.exists(out_tif):
        with rasterio.open(out_tif) as src_tif:
            ro_ndvi_masked = src_tif.read(1).astype(np.float32)
            ro_nbr_masked = src_tif.read(2).astype(np.float32)
    else:
        ro_ndvi_masked = np.full((ref_h, ref_w), -9999.0, dtype=np.float32)
        ro_nbr_masked = np.full((ref_h, ref_w), -9999.0, dtype=np.float32)

    is_active_forest = (forest_mask_100m >= 30) & (forest_mask_100m <= 100)
    get_cdse_token(force=True)

    print(f"=== Patch strict pe [{snapshot_label}] ({date_from} -> {date_to}) pentru {len(jobs)} zona/zone ===")

    # Pasul 1: fereastra principala pe zona selectata
    for tid, bbox in jobs:
        cache_path = os.path.join(cache_sub, f"{tid}_{date_from}_{date_to}.npz")
        print(f"-> {tid} bbox={bbox}")
        ndvi_tile, nbr_tile, src_tf, downloaded = fetch_tile_sentinel2(
            bbox, date_from, date_to, cache_path=cache_path, force_download=force_download
        )
        tmp_ndvi = project_to_ref(ndvi_tile, src_tf, ref_transform, ref_crs, ref_h, ref_w)
        tmp_nbr = project_to_ref(nbr_tile, src_tf, ref_transform, ref_crs, ref_h, ref_w)

        r_sl, c_sl = bbox_to_ref_slice(bbox, ref_transform, ref_crs, ref_h, ref_w)
        area_forest = is_active_forest[r_sl, c_sl]
        valid_new = area_forest & (tmp_ndvi[r_sl, c_sl] > -9000.0)
        if only_missing:
            target_pixels = valid_new & (ro_ndvi_masked[r_sl, c_sl] <= -9000.0)
        else:
            target_pixels = valid_new

        sub_ndvi = ro_ndvi_masked[r_sl, c_sl]
        sub_nbr = ro_nbr_masked[r_sl, c_sl]
        sub_ndvi[target_pixels] = tmp_ndvi[r_sl, c_sl][target_pixels]
        sub_nbr[target_pixels] = tmp_nbr[r_sl, c_sl][target_pixels]
        print(f"   Actualizati {int(np.sum(target_pixels)):,} pixeli de padure in {tid}.")

        if downloaded:
            time.sleep(PAUSE_BETWEEN_TILES)

    # Pasul 2: fallback pe fereastra extinsa doar pe zona selectata
    if fallback_days > 0:
        ext_from = (datetime.strptime(date_from, "%Y-%m-%d") - timedelta(days=fallback_days)).strftime("%Y-%m-%d")
        ext_to = (datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=fallback_days)).strftime("%Y-%m-%d")
        for tid, bbox in jobs:
            r_sl, c_sl = bbox_to_ref_slice(bbox, ref_transform, ref_crs, ref_h, ref_w)
            missing_in_area = is_active_forest[r_sl, c_sl] & (ro_ndvi_masked[r_sl, c_sl] <= -9000.0)
            if not np.any(missing_in_area):
                continue

            cache_path = os.path.join(cache_sub, f"{tid}_{ext_from}_{ext_to}.npz")
            print(f"   [Fallback {ext_from} -> {ext_to}] {tid} ({int(np.sum(missing_in_area)):,} pixeli lipsa)...")
            ndvi_ext, nbr_ext, src_tf, downloaded = fetch_tile_sentinel2(
                bbox, ext_from, ext_to, cache_path=cache_path, force_download=force_download
            )
            tmp_ndvi = project_to_ref(ndvi_ext, src_tf, ref_transform, ref_crs, ref_h, ref_w)
            tmp_nbr = project_to_ref(nbr_ext, src_tf, ref_transform, ref_crs, ref_h, ref_w)

            fill_now = missing_in_area & (tmp_ndvi[r_sl, c_sl] > -9000.0)
            sub_ndvi = ro_ndvi_masked[r_sl, c_sl]
            sub_nbr = ro_nbr_masked[r_sl, c_sl]
            sub_ndvi[fill_now] = tmp_ndvi[r_sl, c_sl][fill_now]
            sub_nbr[fill_now] = tmp_nbr[r_sl, c_sl][fill_now]
            print(f"   Completati prin fallback {int(np.sum(fill_now)):,} pixeli in {tid}.")

            if downloaded:
                time.sleep(PAUSE_BETWEEN_TILES)

    # Salvare raster actualizat
    prof = ref_profile.copy()
    prof.update(count=2, dtype="float32", nodata=-9999.0, compress="lzw")
    with rasterio.open(out_tif, "w", **prof) as dst:
        dst.write(ro_ndvi_masked, 1)
        dst.write(ro_nbr_masked, 2)
        dst.set_band_description(1, "NDVI_Forest_Only")
        dst.set_band_description(2, "NBR_Forest_Only")
    print(f"Raster actualizat salvat in: {out_tif}")

    # Actualizare GeoPackage pentru snapshot_label
    if update_gpkg and os.path.exists(GPKG_PATH):
        print("Actualizez snapshot-ul in GeoPackage...")
        conn = sqlite3.connect(GPKG_PATH)
        ensure_snapshot_table(conn)
        cur = conn.cursor()

        prev_map = {}
        for cid, p_ndvi, p_nbr in conn.execute(
            """
            SELECT cell_id, ndvi, nbr
            FROM forest_monitoring_snapshots
            WHERE snapshot_label != ? AND ndvi IS NOT NULL
            ORDER BY date_to ASC
            """,
            (snapshot_label,),
        ):
            prev_map[cid] = (p_ndvi, p_nbr)

        rows_db = cur.execute("SELECT cell_id FROM active_forest_grid_100m").fetchall()
        batch = []
        insert_sql = """
            INSERT OR REPLACE INTO forest_monitoring_snapshots
            (cell_id, snapshot_label, date_from, date_to, ndvi, nbr, status, data_source)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """

        for (cell_id,) in rows_db:
            val_ndvi, val_nbr = -9999.0, -9999.0
            try:
                parts = cell_id.split("_")
                r = int(parts[2][1:])
                c = int(parts[3][1:])
                if 0 <= r < ref_h and 0 <= c < ref_w:
                    val_ndvi = float(ro_ndvi_masked[r, c])
                    val_nbr = float(ro_nbr_masked[r, c])
            except (IndexError, ValueError):
                pass

            if val_ndvi > -9000.0:
                if val_ndvi >= 0.60:
                    status = "SANATOASA_DENSA"
                elif val_ndvi >= 0.40:
                    status = "VEGETATIE_MODERATA"
                else:
                    status = "POSIBIL_AFECTATA_SOL_GOL"
                source = "SENTINEL2_SCL"
                ndvi_out = round(val_ndvi, 4)
                nbr_out = round(val_nbr, 4)
            else:
                if cell_id in prev_map:
                    ndvi_out, nbr_out = prev_map[cell_id]
                    status = "COMPLETAT_DIN_ISTORIC"
                    source = "GAP_FILLED_PREV"
                else:
                    ndvi_out, nbr_out = 0.65, 0.40
                    status = "COMPLETAT_BASELINE_NEUTRU"
                    source = "GAP_FILLED_DEFAULT"

            batch.append((cell_id, snapshot_label, date_from, date_to, ndvi_out, nbr_out, status, source))
            if len(batch) >= 50000:
                cur.executemany(insert_sql, batch)
                conn.commit()
                batch.clear()

        if batch:
            cur.executemany(insert_sql, batch)
            conn.commit()
        conn.close()
        print("GeoPackage actualizat.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Patch strict pe o zona/tile pentru un snapshot existent")
    parser.add_argument("--label", required=True, help="Ex: 2026_05_MAI sau 2026_07_IULIE")
    parser.add_argument("--start", required=True, help="Data inceput YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="Data sfarsit YYYY-MM-DD")
    parser.add_argument("--tiles", default=None, help="Lista tile_id separata prin virgula, ex: RO_100KM_014,RO_100KM_015")
    parser.add_argument("--bbox", default=None, help="Bbox WGS84: minlon,minlat,maxlon,maxlat")
    parser.add_argument("--center-lon", type=float, default=None, help="Longitudine punct (ex. centrul Romaniei ~24.97)")
    parser.add_argument("--center-lat", type=float, default=None, help="Latitudine punct (ex. centrul Romaniei ~45.94)")
    parser.add_argument("--fallback-days", type=int, default=10, help="Zile extra pentru completarea golurilor ramase")
    parser.add_argument("--overwrite-area", action="store_true", help="Suprascrie si pixelii deja valizi din zona selectata")
    parser.add_argument("--force-download", action="store_true", help="Ignora cache-ul local si redescarca de la CDSE")
    parser.add_argument("--no-gpkg", action="store_true", help="Actualizeaza doar fisierul .tif, fara GeoPackage")
    args = parser.parse_args()

    patch_snapshot_area(
        snapshot_label=args.label,
        date_from=args.start,
        date_to=args.end,
        tile_ids_csv=args.tiles,
        bbox_csv=args.bbox,
        center_lon=args.center_lon,
        center_lat=args.center_lat,
        fallback_days=args.fallback_days,
        only_missing=not args.overwrite_area,
        force_download=args.force_download,
        update_gpkg=not args.no_gpkg,
    )
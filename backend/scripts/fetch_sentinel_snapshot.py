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

# Pune aici credentialele OAuth din contul tau Copernicus Data Space (CDSE)
CDSE_CLIENT_ID = os.getenv("CDSE_CLIENT_ID", "PUNE_AICI_CLIENT_ID")
CDSE_CLIENT_SECRET = os.getenv("CDSE_CLIENT_SECRET", "PUNE_AICI_CLIENT_SECRET")

TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
PROCESS_URL = "https://sh.dataspace.copernicus.eu/api/v1/process"

REQUEST_TIMEOUT = 300       # secunde (era 120)
MAX_RETRIES = 5             # era 3
PAUSE_BETWEEN_TILES = 1.0   # secunde, ca sa nu lovim rate limit-ul
MAX_CLOUD_COVERAGE = 80     # filtru la nivel de scena (SCL filtreaza oricum pe pixel)

# Evalscript Copernicus:
# - Foloseste benzile B04 (Red), B08 (NIR), B12 (SWIR2) in REFLECTANCE
# - Foloseste SCL (Scene Classification Layer) si dataMask in DN
# - Elimina automat norii, umbrele de nori, zapada si apa
# - Calculeaza NDVI si NBR si returneaza un GeoTIFF pe 2 benzi (float32)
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
  // SCL valid fara nori/umbre:
  // 4 = Vegetation, 5 = Not Vegetated (sol gol/taiere!), 7 = Unclassified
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

# ----------------------------------------------------------------------------
# Token (se reinnoieste singur cand expira)
# ----------------------------------------------------------------------------
_auth = {"token": None, "time": 0.0}


def get_cdse_token(force: bool = False) -> str:
    """Obtine token-ul OAuth2; il reinnoieste dupa 8 minute sau cand e fortat."""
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


# ----------------------------------------------------------------------------
# Descarcare tile (cu retry inteligent si cache pe disc)
# ----------------------------------------------------------------------------
def fetch_tile_sentinel2(
    bbox_wgs84: list[float],
    date_from: str,
    date_to: str,
    cache_path: str | None = None,
    retries: int = MAX_RETRIES,
):
    """
    Descarca mozaicul (NDVI + NBR) pentru un tile de 100x100km,
    filtrand norii si umbrele pixel cu pixel prin SCL in evalscript.
    Daca exista deja in cache, il citeste de pe disc.
    Returneaza (ndvi, nbr, transform, descarcat_acum).
    """
    if cache_path and os.path.exists(cache_path):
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
                # eroare de cerere/evalscript: retry-ul nu ajuta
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


# ----------------------------------------------------------------------------
# Utilitare
# ----------------------------------------------------------------------------
def tile_bbox(feat: dict) -> list[float]:
    """Bbox WGS84 [minlon, minlat, maxlon, maxlat] al unui tile din GeoJSON."""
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
    """Reproiecteaza un tile pe grila de referinta (EPSG:3035, 100 m)."""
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


def tile_has_missing(bbox, missing_mask, ref_transform, ref_crs, ref_h, ref_w) -> bool:
    """True daca in zona tile-ului mai exista celule de padure fara date."""
    xmin, ymin, xmax, ymax = transform_bounds("EPSG:4326", ref_crs, *bbox)
    rows, cols = rowcol(ref_transform, [xmin, xmax], [ymax, ymin])
    r0, r1 = max(0, min(rows)), min(ref_h, max(rows) + 1)
    c0, c1 = max(0, min(cols)), min(ref_w, max(cols) + 1)
    if r0 >= r1 or c0 >= c1:
        return False
    return bool(missing_mask[r0:r1, c0:c1].any())


def ensure_snapshot_table(conn: sqlite3.Connection):
    """Creeaza tabela istorica in GPKG pentru stocarea seriilor de timp (Mai, Iulie, Sept, etc.)."""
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


# ----------------------------------------------------------------------------
# Pipeline principal
# ----------------------------------------------------------------------------
def process_romania_snapshot(
    snapshot_label: str,
    date_from: str,
    date_to: str,
    tile_limit: int | None = None,
    fallback_days: int = 10,
):
    """
    Pipeline complet:
    1. Itereaza prin tile-urile Romaniei si descarca NDVI + NBR curatate cu SCL
       (tile-urile deja descarcate se iau din cache, deci poti relua rularea)
    2. Aliniaza la grila exacta de 100x100m a Romaniei (EPSG:3035)
    3. Aplica filtrul de padure activa (>=30% din CLMS) si completeaza golurile ramase
    4. Salveaza valorile pentru toate celulele active in GeoPackage
    """
    os.makedirs(OUT_DIR, exist_ok=True)
    cache_sub = os.path.join(CACHE_DIR, snapshot_label)
    print(f"=== Pornesc achizitia pe TOATA ROMANIA pentru [{snapshot_label}] ({date_from} -> {date_to}) ===")

    get_cdse_token(force=True)

    with open(BORDER_GEOJSON, "r", encoding="utf-8") as f:
        tiles_fc = json.load(f)

    with rasterio.open(REF_TIF_PATH) as ref:
        ref_crs = ref.crs
        ref_transform = ref.transform
        ref_h, ref_w = ref.height, ref.width
        forest_mask_100m = ref.read(1)

    ro_ndvi = np.full((ref_h, ref_w), -9999.0, dtype=np.float32)
    ro_nbr = np.full((ref_h, ref_w), -9999.0, dtype=np.float32)

    features = tiles_fc["features"][:tile_limit] if tile_limit else tiles_fc["features"]
    failed_tiles = []

    # ---------------- Pasul 1: fereastra principala ----------------
    for idx, feat in enumerate(features, start=1):
        tile_id = feat["properties"]["tile_id"]
        bbox = tile_bbox(feat)
        cache_path = os.path.join(cache_sub, f"{tile_id}_{date_from}_{date_to}.npz")

        print(f"[{idx}/{len(features)}] {tile_id} -> interoghez Copernicus...")
        try:
            ndvi_tile, nbr_tile, src_tf, downloaded = fetch_tile_sentinel2(
                bbox, date_from, date_to, cache_path
            )
        except Exception as exc:
            print(f"   !! Tile-ul {tile_id} a esuat definitiv: {exc}")
            failed_tiles.append(tile_id)
            continue

        tmp_ndvi = project_to_ref(ndvi_tile, src_tf, ref_transform, ref_crs, ref_h, ref_w)
        tmp_nbr = project_to_ref(nbr_tile, src_tf, ref_transform, ref_crs, ref_h, ref_w)

        valid = tmp_ndvi > -9000.0
        ro_ndvi[valid] = tmp_ndvi[valid]
        ro_nbr[valid] = tmp_nbr[valid]

        if downloaded:
            time.sleep(PAUSE_BETWEEN_TILES)

    # Aplicam filtrul de padure activa (>= 30% acoperire forestiera din grila Romaniei)
    is_active_forest = (forest_mask_100m >= 30) & (forest_mask_100m <= 100)
    ro_ndvi_masked = np.where(is_active_forest, ro_ndvi, -9999.0)
    ro_nbr_masked = np.where(is_active_forest, ro_nbr, -9999.0)

    # ---------------- Pasul 2: fallback pe fereastra extinsa ----------------
    missing_mask = is_active_forest & (ro_ndvi_masked <= -9000.0)
    if np.any(missing_mask) and fallback_days > 0:
        ext_from = (datetime.strptime(date_from, "%Y-%m-%d") - timedelta(days=fallback_days)).strftime("%Y-%m-%d")
        ext_to = (datetime.strptime(date_to, "%Y-%m-%d") + timedelta(days=fallback_days)).strftime("%Y-%m-%d")
        print(f"Completez golurile ramase ({int(np.sum(missing_mask)):,} celule) pe fereastra extinsa {ext_from} -> {ext_to}...")

        for idx, feat in enumerate(features, start=1):
            tile_id = feat["properties"]["tile_id"]
            bbox = tile_bbox(feat)

            # sarim peste tile-urile fara goluri
            if not tile_has_missing(bbox, missing_mask, ref_transform, ref_crs, ref_h, ref_w):
                continue

            cache_path = os.path.join(cache_sub, f"{tile_id}_{ext_from}_{ext_to}.npz")
            print(f"   [Fallback {idx}/{len(features)}] {tile_id}...")
            try:
                ndvi_ext, nbr_ext, src_tf, downloaded = fetch_tile_sentinel2(
                    bbox, ext_from, ext_to, cache_path
                )
            except Exception as exc:
                print(f"   !! Fallback esuat pentru {tile_id}: {exc}")
                continue

            tmp_ndvi = project_to_ref(ndvi_ext, src_tf, ref_transform, ref_crs, ref_h, ref_w)
            tmp_nbr = project_to_ref(nbr_ext, src_tf, ref_transform, ref_crs, ref_h, ref_w)

            fill_now = missing_mask & (tmp_ndvi > -9000.0)
            ro_ndvi_masked[fill_now] = tmp_ndvi[fill_now]
            ro_nbr_masked[fill_now] = tmp_nbr[fill_now]
            missing_mask = is_active_forest & (ro_ndvi_masked <= -9000.0)

            if downloaded:
                time.sleep(PAUSE_BETWEEN_TILES)
            if not np.any(missing_mask):
                break

    if failed_tiles:
        print(f"ATENTIE: tile-uri esuate in pasul principal: {failed_tiles}. "
              f"Reruleaza scriptul, cele reusite se iau din cache.")

    # ---------------- Salvare raster ----------------
    out_tif = os.path.join(OUT_DIR, f"sentinel2_forest_{snapshot_label}.tif")
    with rasterio.open(REF_TIF_PATH) as ref:
        prof = ref.profile.copy()
        prof.update(count=2, dtype="float32", nodata=-9999.0, compress="lzw")
        with rasterio.open(out_tif, "w", **prof) as dst:
            dst.write(ro_ndvi_masked, 1)
            dst.write(ro_nbr_masked, 2)
            dst.set_band_description(1, "NDVI_Forest_Only")
            dst.set_band_description(2, "NBR_Forest_Only")

    print(f"Raster filtrat pe paduri salvat in: {out_tif}")

    # ---------------- Salvare in GeoPackage ----------------
    print("Actualizez TOATE celulele de padure din GeoPackage...")
    conn = sqlite3.connect(GPKG_PATH)
    ensure_snapshot_table(conn)
    cur = conn.cursor()

    # Ultima valoare cunoscuta per celula (fara fetchall: citim pe rand, ordonat
    # crescator dupa data, deci ultima valoare suprascrie pe cele vechi)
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

    insert_sql = """
        INSERT OR REPLACE INTO forest_monitoring_snapshots
        (cell_id, snapshot_label, date_from, date_to, ndvi, nbr, status, data_source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """

    rows_db = cur.execute("SELECT cell_id FROM active_forest_grid_100m").fetchall()
    batch = []
    direct_cells = 0
    filled_cells = 0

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
            pass  # format neasteptat de cell_id -> tratat ca celula fara date

        if val_ndvi > -9000.0:
            direct_cells += 1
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
            filled_cells += 1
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
    print(
        f"GATA [{snapshot_label}]! Total celule: {len(rows_db):,} | "
        f"Direct Sentinel-2: {direct_cells:,} | Completate automat: {filled_cells:,}"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Copernicus Sentinel-2 Forest Monitoring")
    parser.add_argument("--label", default="2026_05_MAI", help="Eticheta snapshot")
    parser.add_argument("--start", default="2026-05-01", help="Data inceput YYYY-MM-DD")
    parser.add_argument("--end", default="2026-05-31", help="Data sfarsit YYYY-MM-DD")
    parser.add_argument("--limit-tiles", type=int, default=None, help="Optional: limiteaza la N tile-uri")
    parser.add_argument("--fallback-days", type=int, default=10, help="Zile extra in stanga/dreapta pentru completarea golurilor")
    args = parser.parse_args()

    process_romania_snapshot(
        snapshot_label=args.label,
        date_from=args.start,
        date_to=args.end,
        tile_limit=args.limit_tiles,
        fallback_days=args.fallback_days,
    )
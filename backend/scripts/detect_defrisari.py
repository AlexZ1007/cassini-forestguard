import argparse
import csv
import os

import numpy as np
import rasterio
from rasterio.warp import transform as warp_transform
from scipy import ndimage

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAP_DIR = os.environ.get("FORESTGUARD_SNAPSHOT_DIR") or os.path.join(BASE_DIR, "data", "snapshots")

NODATA_IN = -9999.0
INTACT, CANDIDAT, NECUNOSCUT = 0, 1, 255


def main():
    p = argparse.ArgumentParser(description="Detectie candidati defrisare intre doua snapshot-uri")
    p.add_argument("--before", required=True, help="Eticheta snapshot-ului mai vechi, ex. 2026_05_MAI")
    p.add_argument("--after", required=True, help="Eticheta snapshot-ului mai nou, ex. 2026_07_IULIE")
    p.add_argument("--d-ndvi", type=float, default=0.25, help="Scadere minima NDVI (default 0.25)")
    p.add_argument("--d-nbr", type=float, default=0.20, help="Scadere minima NBR (default 0.20)")
    p.add_argument("--max-ndvi", type=float, default=0.50, help="NDVI maxim in snapshot-ul nou (default 0.50)")
    p.add_argument("--min-cells", type=int, default=3, help="Nr. minim de celule vecine intr-un grup (default 3)")
    args = p.parse_args()

    path_b = os.path.join(SNAP_DIR, f"sentinel2_forest_{args.before}.tif")
    path_a = os.path.join(SNAP_DIR, f"sentinel2_forest_{args.after}.tif")

    with rasterio.open(path_b) as src:
        b_ndvi = src.read(1)
        b_nbr = src.read(2)
        profile = src.profile.copy()
        transform = src.transform
        crs = src.crs
    with rasterio.open(path_a) as src:
        a_ndvi = src.read(1)
        a_nbr = src.read(2)

    # 1. Celule cu date REALE in ambele luni (-9999 = fara date reale / completat)
    valid = (b_ndvi > -9000.0) & (a_ndvi > -9000.0)

    # 2. Diferentele (iulie - mai): valori negative = scadere
    d_ndvi = np.where(valid, a_ndvi - b_ndvi, 0.0)
    d_nbr = np.where(valid, a_nbr - b_nbr, 0.0)

    # 3. Celule candidate: scadere mare la ambii indici + NDVI final mic
    cand = (
        valid
        & (d_ndvi < -args.d_ndvi)
        & (d_nbr < -args.d_nbr)
        & (a_ndvi < args.max_ndvi)
    )

    # 4. Pastram doar grupurile de celule vecine (8 vecini), minim N celule
    labels, n_labels = ndimage.label(cand, structure=np.ones((3, 3)))
    if n_labels > 0:
        sizes = ndimage.sum(cand, labels, index=np.arange(1, n_labels + 1))
        keep_ids = np.where(sizes >= args.min_cells)[0] + 1
    else:
        keep_ids = np.array([], dtype=int)
    keep = np.isin(labels, keep_ids)

    # 5. Raster rezultat: 0 = intact, 1 = candidat defrisare, 255 = necunoscut (fara date reale)
    out = np.full(valid.shape, NECUNOSCUT, dtype=np.uint8)
    out[valid] = INTACT
    out[keep] = CANDIDAT

    out_name = f"defrisari_{args.before}_vs_{args.after}"
    out_tif = os.path.join(SNAP_DIR, out_name + ".tif")
    profile.update(count=1, dtype="uint8", nodata=NECUNOSCUT, compress="lzw")
    with rasterio.open(out_tif, "w", **profile) as dst:
        dst.write(out, 1)
        dst.set_band_description(1, "0=intact, 1=candidat defrisare, 255=necunoscut")

    # 6. CSV cu grupurile gasite (cele mai mari primele), cu coordonate WGS84
    objs = ndimage.find_objects(labels)
    res_m = abs(transform.a) * abs(transform.e)  # aria unei celule in m^2
    rows_csv = []
    for lab in keep_ids:
        sl = objs[lab - 1]
        mask = labels[sl] == lab
        rr, cc = np.nonzero(mask)
        rr = rr + sl[0].start
        cc = cc + sl[1].start
        x, y = transform * (cc.mean() + 0.5, rr.mean() + 0.5)
        lon, lat = warp_transform(crs, "EPSG:4326", [x], [y])
        rows_csv.append(
            {
                "group_id": int(lab),
                "n_cells": int(len(rr)),
                "area_ha": round(len(rr) * res_m / 10000.0, 2),
                "mean_d_ndvi": round(float(d_ndvi[rr, cc].mean()), 3),
                "mean_d_nbr": round(float(d_nbr[rr, cc].mean()), 3),
                "lon": round(lon[0], 6),
                "lat": round(lat[0], 6),
            }
        )
    rows_csv.sort(key=lambda r: r["n_cells"], reverse=True)

    out_csv = os.path.join(SNAP_DIR, out_name + ".csv")
    with open(out_csv, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f, fieldnames=["group_id", "n_cells", "area_ha", "mean_d_ndvi", "mean_d_nbr", "lon", "lat"]
        )
        w.writeheader()
        w.writerows(rows_csv)

    n_unknown = int(np.sum(out == NECUNOSCUT))
    print(f"Celule comparate (date reale in ambele luni): {int(valid.sum()):,}")
    print(f"Celule necunoscute (-9999 intr-una din luni):  {n_unknown:,}")
    print(f"Celule candidate (dupa filtrul de grup):       {int(keep.sum()):,}")
    print(f"Grupuri gasite (>= {args.min_cells} celule):              {len(keep_ids):,}")
    print(f"Raster: {out_tif}")
    print(f"CSV:    {out_csv}")


if __name__ == "__main__":
    main()
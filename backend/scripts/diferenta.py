import numpy as np
import rasterio

mai_path = "sentinel2_forest_2026_05_MAI.tif"
iulie_path = "sentinel2_forest_2026_07_IULIE.tif"
out_path = "diff_NBR_iulie_minus_mai.tif"

nodata_val = -9999.0

with rasterio.open(mai_path) as src_mai, rasterio.open(iulie_path) as src_iulie:
    mai_nbr = src_mai.read(2).astype("float32")
    iulie_nbr = src_iulie.read(2).astype("float32")
    profile = src_iulie.profile.copy()

valid = (
    (mai_nbr > -9000) & np.isfinite(mai_nbr) &
    (iulie_nbr > -9000) & np.isfinite(iulie_nbr)
)

diff_nbr = np.where(valid, iulie_nbr - mai_nbr, nodata_val).astype("float32")

profile.update(
    count=1,
    dtype="float32",
    nodata=nodata_val,
    compress="lzw"
)

with rasterio.open(out_path, "w", **profile) as dst:
    dst.write(diff_nbr, 1)

print("Gata! Salvat în:", out_path)
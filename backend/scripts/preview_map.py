import json
import os
import sqlite3
import struct
import webbrowser
import numpy as np
import rasterio
from rasterio.warp import Resampling, calculate_default_transform, reproject
import base64
from io import BytesIO
from PIL import Image

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GPKG_PATH = os.path.join(BASE_DIR, "data", "processed", "active_forest_grid_100m_strict_RO.gpkg")
TIF_PATH = os.path.join(BASE_DIR, "data", "raw", "mozaic_clms_2024_strict_RO.tif")
OUT_HTML = os.path.join(BASE_DIR, "preview_harta.html")

# 1. Generam imaginea RGBA pe TOATA Romania la 100x100m (se incarca instant in browser)
with rasterio.open(TIF_PATH) as src:
    dst_crs = "EPSG:4326"
    transform, width, height = calculate_default_transform(
        src.crs, dst_crs, src.width, src.height, *src.bounds
    )
    # Redimensionam usor pentru afisare rapida in browser pastrand detaliul
    scale = 2
    w_out, h_out = width // scale, height // scale
    transform_out = transform * rasterio.Affine.scale(scale, scale)

    arr = np.zeros((h_out, w_out), dtype=np.uint8)
    reproject(
        source=rasterio.band(src, 1),
        destination=arr,
        src_transform=src.transform,
        src_crs=src.crs,
        dst_transform=transform_out,
        dst_crs=dst_crs,
        resampling=Resampling.nearest,
    )
    bounds = rasterio.transform.array_bounds(h_out, w_out, transform_out)  # (ymin, xmin, ymax, xmax)

rgba = np.zeros((h_out, w_out, 4), dtype=np.uint8)
rgba[(arr >= 30) & (arr < 70)] = [50, 205, 50, 190]     # Padure medie (verde deschis)
rgba[(arr >= 70) & (arr <= 100)] = [0, 100, 0, 225]     # Padure densa (verde inchis)

buf = BytesIO()
Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG")
img_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

# 2. Luam si un esantion de 3.000 de patratele vectoriale 100x100m (zona Brasov / Carpati)
conn = sqlite3.connect(GPKG_PATH)
rows = conn.execute(
    """
    SELECT g.geom, g.cell_id, g.forest_pct, g.categorie
    FROM active_forest_grid_100m g
    JOIN rtree_active_forest_grid_100m_geom r ON g.fid = r.id
    WHERE r.minx >= 25.45 AND r.maxx <= 25.65 AND r.miny >= 45.55 AND r.maxy <= 45.70
    LIMIT 4000
    """
).fetchall()
conn.close()

features = []
for geom_blob, cell_id, pct, cat in rows:
    # Offset corect: 8 bytes GP header + 13 bytes WKB Polygon header = 21
    coords = [list(struct.unpack("<2d", geom_blob[21 + i * 16 : 37 + i * 16])) for i in range(5)]
    features.append(
        {
            "type": "Feature",
            "properties": {"id": cell_id, "pct": pct, "cat": cat},
            "geometry": {"type": "Polygon", "coordinates": [coords]},
        }
    )

geojson_str = json.dumps({"type": "FeatureCollection", "features": features})

html_content = f"""<!DOCTYPE html>
<html>
<head>
  <meta charset="utf-8" />
  <title>Romania - Grid Forestier 100x100m (7.77M celule)</title>
  <link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" />
  <script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"></script>
  <style>body, #map {{ margin: 0; height: 100vh; }}</style>
</head>
<body>
  <div id="map"></div>
  <script>
    const m = L.map("map").setView([45.9432, 24.9668], 7);
    const sat = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{{z}}/{{y}}/{{x}}", {{
      attribution: "Esri Satellite"
    }}).addTo(m);

    // Stratul 1: Toata Romania colorata la 100x100m
    const roOverlay = L.imageOverlay(
      "data:image/png;base64,{img_b64}",
      [[{bounds[0]}, {bounds[1]}], [{bounds[2]}, {bounds[3]}]],
      {{ opacity: 0.85 }}
    ).addTo(m);

    // Stratul 2: Patratele vectoriale 100x100m (ex. zona Brasov - da zoom in acolo!)
    const gridLayer = L.geoJSON({geojson_str}, {{
      style: (f) => ({{
        fillColor: f.properties.pct >= 70 ? "#006400" : "#32cd32",
        color: "#00ff66",
        weight: 0.8,
        fillOpacity: 0.45
      }}),
      onEachFeature: (f, layer) => {{
        layer.bindPopup(f.properties.id + " — Pădure: " + f.properties.pct + "%");
      }}
    }}).addTo(m);

    L.control.layers({{"Satelit": sat}}, {{
      "Păduri România (100x100m)": roOverlay,
      "Celule vectoriale 100x100m (Brașov)": gridLayer
    }}).addTo(m);
  </script>
</body>
</html>"""

with open(OUT_HTML, "w", encoding="utf-8") as f:
    f.write(html_content)

print(f"Harta salvata in: {OUT_HTML}")
webbrowser.open(OUT_HTML)
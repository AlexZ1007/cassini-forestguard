"""Client for the forest-unit layer (gis.mmap.ro ArcGIS FeatureServer) [spec 3.2, stage 5].

Whole districts (``directie`` + ``ocol``) are downloaded and cached, then matched locally
[R-GIS-1]. Responses are cached under ``10_raw/arcgis`` keyed by URL + parameters, so a re-run
never refetches. ``offline=True`` raises instead of touching the network.

Observed service facts (2026-11): native CRS Web Mercator (wkid 102100), ``maxRecordCount``
2000, ``directie`` holds the county code (``MM``), ``ocol`` uses underscores (``Baia_Sprie``),
``up`` is a double, ``spr`` is in hectares, ``an`` ranges 2017-2026.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

from forestguard.costdata.io import HttpError, cached_json, short_hash


class OfflineCacheMiss(RuntimeError):
    pass


class ArcGis:
    def __init__(self, cfg_section: dict, cache_dir: Path, offline: bool = False):
        self.url = cfg_section["layer_url"].rstrip("/") + "/query"
        self.page = int(cfg_section.get("page_size", 2000))
        self.kw = {
            "timeout": float(cfg_section.get("timeout_s", 60)),
            "max_retries": int(cfg_section.get("max_retries", 6)),
            "rate_per_s": float(cfg_section.get("requests_per_second", 2.0)),
        }
        self.cache = cache_dir
        self.offline = offline

    def _get(self, params: dict) -> tuple[dict, str]:
        if self.offline:
            key = short_hash(self.url, json.dumps(params, sort_keys=True), n=24)
            path = self.cache / f"{key}.json.gz"
            if not path.exists():
                raise OfflineCacheMiss(f"not cached: {params.get('where')}")
            with gzip.open(path, "rt", encoding="utf-8") as f:
                return json.load(f), key
        return cached_json(self.cache, self.url, params, **self.kw)

    def districts(self) -> list[tuple[str, str]]:
        body, _ = self._get(
            {
                "where": "1=1",
                "returnDistinctValues": "true",
                "outFields": "directie,ocol",
                "returnGeometry": "false",
                "orderByFields": "directie,ocol",
                "f": "json",
                "resultRecordCount": str(self.page),
            }
        )
        return sorted(
            {
                (f["attributes"]["directie"], f["attributes"]["ocol"])
                for f in body.get("features", [])
                if f["attributes"].get("directie") and f["attributes"].get("ocol")
            }
        )

    def district_features(self, directie: str, ocol: str) -> tuple[list[dict], list[str]]:
        """All features of one district (GeoJSON, EPSG:4326) and the cache keys of the pages."""
        where = f"directie='{directie.replace(chr(39), '')}' AND ocol='{ocol.replace(chr(39), '')}'"
        count, _ = self._get({"where": where, "returnCountOnly": "true", "f": "json"})
        expected = int(count.get("count", 0))
        feats: list[dict] = []
        keys: list[str] = []
        offset = 0
        while offset < expected:
            body, key = self._get(
                {
                    "where": where,
                    "outFields": "*",
                    "returnGeometry": "true",
                    "outSR": "4326",
                    "f": "geojson",
                    "orderByFields": "objectid",
                    "resultOffset": str(offset),
                    "resultRecordCount": str(self.page),
                }
            )
            page = body.get("features", [])
            keys.append(key)
            if not page:
                break
            feats += page
            offset += len(page)
        ids = [f.get("properties", {}).get("objectid") for f in feats]
        if len(feats) != expected or len(set(ids)) != len(ids):
            raise HttpError(
                f"pagination mismatch for {where}: got {len(feats)} unique "
                f"{len(set(ids))}, expected {expected}"
            )
        return feats, keys

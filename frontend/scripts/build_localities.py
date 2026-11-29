"""Builds ``public/localities.json`` from the GeoNames Romania export (CC BY 4.0).

Usage: python build_localities.py path/to/RO.zip
Source: https://download.geonames.org/export/dump/RO.zip
"""

import json
import re
import sys
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "public" / "localities.json"
# Abandoned, historical, destroyed and former-capital entries are not places to search for.
SKIP = {"PPLQ", "PPLH", "PPLW", "PPLCH"}
# GeoNames uses cedilla letters (Romanian uses comma below) and has a few "ã" typos for "ă".
SPELLING = str.maketrans("ŞşŢţÃã", "ȘșȚțĂă")
ADMIN_PREFIX = re.compile(r"^(Comuna|Comunei|Oraș|Orașul|Municipiul|Municipiu)\s+")
EXONYMS = {"Bucharest": "București"}


def main(path: str) -> None:
    text = zipfile.ZipFile(path).read("RO.txt").decode("utf-8")
    rows = [line.split("\t") for line in text.splitlines()]
    clean = lambda s: s.translate(SPELLING)
    # Columns: 1 name, 4 lat, 5 lon, 6 class, 7 code, 10 county id, 11 commune id, 14 population.
    counties = {r[10]: clean(r[1]) for r in rows if r[7] == "ADM1"}
    communes = {(r[10], r[11]): ADMIN_PREFIX.sub("", clean(r[1])) for r in rows if r[7] == "ADM2"}
    county_ids = sorted(counties, key=counties.get)

    places = []
    for r in rows:
        if r[6] != "P" or r[7] in SKIP:
            continue
        name = EXONYMS.get(r[1], clean(r[1]))
        places.append([
            name,
            county_ids.index(r[10]) if r[10] in counties else -1,
            communes.get((r[10], r[11]), ""),
            round(float(r[5]), 5),
            round(float(r[4]), 5),
            int(r[14] or 0),
        ])
    places.sort(key=lambda p: (-p[5], p[0], p[1]))

    data = {
        "attribution": "GeoNames (geonames.org), CC BY 4.0",
        "counties": [counties[i] for i in county_ids],
        # [name, county index or -1, commune, lon, lat, population]
        "places": places,
    }
    OUT.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"{len(places)} places, {len(data['counties'])} counties -> {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main(sys.argv[1])

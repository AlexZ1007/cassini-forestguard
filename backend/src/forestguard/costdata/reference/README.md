# Reference tables (versioned in git)

| File | Content | Used by |
|---|---|---|
| `ds_codes.csv` | County / forestry directorate name -> ArcGIS `directie` code | parcels |
| `os_aliases.csv` | SEAP spelling of a forest district (`ds_code`, `raw`) -> ArcGIS `ocol` name; `Tg`/`Tirgu` -> `Targu` is handled in code | parcels |
| `species_groups.csv` | Species names in SEAP calculation sheets -> species group | observations |
| `price_index.csv` | Annual CPI (INS, any base). **Empty on purpose**: fill one row per year (`year,index,series,provisional,retrieved_at`) from INS TEMPO. While empty, targets stay nominal and rows carry `not_deflated`. | build |

Names are matched with `normalize.name_key` (no diacritics, case-insensitive).

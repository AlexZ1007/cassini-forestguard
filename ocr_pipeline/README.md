# SEAP OCR pipeline (hosted, OpenRouter)

Reads scanned SEAP tender documents (Romanian, often tilted or rotated) with a vision model on
[OpenRouter](https://openrouter.ai) and writes the `seap_*.csv` tables that the cost dataset
pipeline (`forestguard costdata`) reads. It replaces the earlier Tesseract extractor; the output
columns are the same.

## Setup

```powershell
cd ocr_pipeline
uv venv .venv
uv pip install --python .venv -r requirements.txt
copy .env.example .env   # then put your OPENROUTER_API_KEY in .env
```

(`python -m venv .venv` + `.venv\Scripts\pip install -r requirements.txt` works too.)

## Run

```powershell
# 1. check orientation / deskew on a few pages, no API calls (previews in output/_preview)
ocr_pipeline\.venv\Scripts\python ocr_pipeline\seap_ocr.py D:\path\to\SEAP --dry-run --limit-pages 20

# 2. small paid test, capped at $1
ocr_pipeline\.venv\Scripts\python ocr_pipeline\seap_ocr.py D:\path\to\SEAP --limit-pages 20 --max-cost 1

# 3. everything
ocr_pipeline\.venv\Scripts\python ocr_pipeline\seap_ocr.py D:\path\to\SEAP --max-cost 40

# 4. build the dataset from the new CSVs
cd backend
.venv\Scripts\forestguard costdata run --csv-dir ..\ocr_pipeline\output --force
```

Re-running is free for pages already read: every answer is cached in `output/_cache`
(by file hash, page, model and prompt version). Change `--model` and only the new model's
pages are paid for.

## What happens per page

1. Render at 300 DPI (PyMuPDF), grayscale.
2. Local orientation fix (text running top-to-bottom -> rotate 90 deg) and deskew (tilt up to
   +-8 deg, projection-profile method).
3. One model call with a strict JSON schema: page type (`catalog_partizi`, `fisa_calcul`,
   `deviz_exploatare`, `general`), header (DS, OS, dates, SUMAL numbers), full text, and the
   table rows. Values are transcribed exactly as printed (Romanian number format, diacritics,
   Roman-numeral UP); the model is told never to compute or fill in values.
4. If the model reports the page is still rotated (e.g. upside down), it is rotated and read
   again.
5. Arithmetic checks: volume x price = value, 1 % guarantee, VMT x volume = minimum value,
   sum of UA volumes = lot volume, manopera + materials = line total, SUMAL code format. A page
   with any failed check is read again by `--verify-model`; the reading with fewer failures is
   kept.

## Output (`--out`, default `ocr_pipeline/output`)

| File | Content |
|---|---|
| `seap_fisiere_index.csv` | One row per file: sha256, pages, byte-identical duplicates, page types found |
| `seap_pagini_ocr.csv` | One row per page: type, rotation, header fields, full text |
| `seap_catalog_partizi.csv` | Lot catalogue rows (UP / UA / SUMAL per lot) |
| `seap_fise_calcul_partizi.csv` | Calculation sheet: one row per UA, lot totals repeated |
| `seap_fise_calcul_sortimente.csv` | Assortment rows |
| `seap_devize_operatii.csv` | Deviz lines (operation / subtotal / summary) |
| `ocr_qa_pages.csv` | Per page: model used, rotation, skew, checks passed/failed, cost, errors |

Sort `ocr_qa_pages.csv` by `checks_failed` to find the pages worth a manual look.

## Models

Defaults (change with `--model` / `--verify-model` or `.env`):

| Role | Default | Price on OpenRouter (Nov 2026, per M tokens in/out) |
|---|---|---|
| Main reader | `google/gemini-3.8-flash` | $0.83 / $4.12 |
| Second reading for pages that fail checks | `anthropic/claude-sonnet-5.5` | $2 / $10 |

Rough cost: about 4k input + 2k output tokens per page, so about $0.01 per page with the main
model, plus the second readings. Benchmark before the full run: hand-check 20-30 pages and
compare 2-3 models with `--model`, e.g. `qwen/qwen3-vl-235b-a22b-instruct` (cheap),
`google/gemini-3.1-pro-preview`, `anthropic/claude-opus-5.5` (most expensive). Each model's
answers are cached separately.

Any OpenRouter model with image input works. Models without structured-output support fall back
to plain JSON mode automatically.

## Notes

- Page images are sent to OpenRouter and the model provider it routes to. SEAP documents are
  public tender documents; do not point the script at folders with non-public files.
- Byte-identical copies (`file (1).pdf`) are listed in the index but read only once; pass
  `--include-duplicates` to read them too.
- Images (`.png`, `.jpg`, `.tif`) are read as well; other files are skipped.

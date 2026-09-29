# Evaluation dataset

`eval/golden/` is intentionally ignored because it may contain evaluation documents.
It follows the architecture contract: every case has a source document, `expected.json`,
and `template.json`.

Build synthetic invoice cases with:

```sh
/Users/ayodhya/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 scripts/build_eval_dataset.py
```

Build deterministic handwritten and phone-camera variants with:

```sh
/Users/ayodhya/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 scripts/build_image_eval_cases.py
```

Fetch the fifty real receipt fixtures with:

```sh
bash scripts/fetch_eval_receipts.sh
```

Verify the assembled corpus (from the repository root) with:

```sh
PYTHONPATH=backend/src /Users/ayodhya/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3 scripts/verify_eval_dataset.py
```

The real fixtures are from `jsdnrs/ICDAR2019-SROIE`, an attributed CC-BY-4.0
distribution of the ICDAR 2019 Scanned Receipts OCR and Information Extraction dataset.
Each downloaded case includes `source.json` with its source record and attribution.
Synthetic cases cover comma decimals, credit notes, multi-page lines, prompt injection,
missing required data, arithmetic mismatch, invalid date order, handwriting, rotation,
low light, blur, low resolution, and JPEG compression.

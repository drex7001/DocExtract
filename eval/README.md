# Evaluation

`docextract eval` runs the extraction pipeline directly — preprocessing, the `extract` route, validation,
escalation, the decision — on a directory of cases and prints the ARCHITECTURE.md §16 metrics: field
accuracy, line-item recall/precision, validation pass rate, auto-completion rate, cost per 1,000 pages and
p50/p95 latency. No database or queue is involved. See `docs-site/llm.md` for how it fits model
certification.

```sh
uv run docextract eval --model openai:gpt-6-luna              # one model on the extract route (real calls, real cost)
uv run docextract eval --cases eval/benchmark --json          # machine-readable
uv run docextract eval --route escalate --model anthropic:claude-sonnet-5-5 --no-escalation
uv run docextract eval --fail-under 0.95                      # exit 1 below 95 % field accuracy (CI gate)
uv run docextract eval --model fake:seed                      # offline self-test of the harness
```

Without `--cases` it uses your local `eval/golden/` when that has cases, otherwise the committed
`eval/benchmark/`; `--model fake:…` uses `eval/seed/` (the only cases with canned Fake answers).

## Three folders

| Folder | In git? | What |
|---|---|---|
| `eval/seed/` | yes | 11 synthetic cases with canned Fake-provider answers: the pipeline's hard paths (scan, rotated photo, encrypted PDF, broken text layer, injection …) and one case per built-in template, offline, in CI and in the demo stack. `scripts/make_seed_fixtures.py` |
| `eval/benchmark/` | yes | The shared benchmark for comparing real models: 16 fictional cases — 8 born-digital PDFs (`scripts/build_eval_dataset.py`), 7 handwritten / phone-camera variants (`scripts/build_image_eval_cases.py`) and one AI-generated handwritten photo, hand-labelled. Every case is checked by `scripts/verify_eval_dataset.py` (in the test suite) |
| `eval/golden/` | **never** | Your real documents and anything whose licence doesn't allow republishing. Gitignored, because the repository is public |

The same benchmark on every machine: clone, then `uv run docextract eval --cases eval/benchmark --model …`.

### Real receipts (local only)

`bash scripts/fetch_eval_receipts.sh` downloads 50 real receipts from the ICDAR 2019 SROIE test split into
`eval/golden/` (needs `curl` and `jq`). A Hugging Face mirror labels them CC-BY-4.0, but the original data is
distributed after registration and we could not verify a licence that allows republishing them, so they are
never committed; the script gives every teammate the same fifty cases. The verifier refuses them in
`eval/benchmark/`.

## Case format

One directory per case:

| File | |
|---|---|
| `document.<pdf\|jpg\|png\|webp\|heic>` | The document (required; the type is checked by content) |
| `expected.json` | The correct result in the template's shape — **only what is printed**: a value missing from the document is `null`, never inferred (a `$` sign is not a currency code). Amounts may be JSON numbers or numeric strings; both compare as exact decimals. Omit it for documents that must fail |
| `template.json` | Optional: a full template definition; otherwise the built-in named in `case.json` (default `invoice`) |
| `case.json` | Optional: `{"template": "invoice", "failure_code": "pdf_encrypted", "description": "…"}` |
| `source.json` | Required in `eval/benchmark/`: `origin` (`synthetic`, `ai-generated`, `external`), `licence` (`project`, `CC0-1.0`, `CC-BY-4.0` + `attribution`), `fictional: true` for generated documents, `source_url` for external ones, `expected_validation` (`pass` / `fail`, checked against the rules engine), `sha256` of the document, `focus` |
| `fake.json` | Optional: the Fake provider's answers for this document (`extract`, `escalate`, `classify`) |

Scoring: leaf fields outside line items must equal the expected value (strings ignore case and extra
whitespace, numbers compare as decimals, `null` equals `null`); a line item counts as matched when every one
of its fields matches an expected row.

## Adding or changing benchmark cases

1. Generate the document (or add one you may publish) and write `expected.json` from what is **on the page**.
2. Write `source.json` (above); `sha256` is `shasum -a 256 document.*`.
3. `uv run python scripts/verify_eval_dataset.py` — it must print `OK`; the test suite runs it too.
4. Look at the rendered page (`docextract eval` output or the dev stack's page image): wrong labels make the
   benchmark lie about every model.

Regenerating the synthetic cases (the outputs are committed; nobody has to):

```sh
uv run --with reportlab==4.5.1 python scripts/build_eval_dataset.py   # PDFs 01-08 (reportlab is not a project dependency)
uv run python scripts/build_image_eval_cases.py                       # 22-28; needs macOS (Bradley Hand font, sips)
uv run python scripts/make_seed_fixtures.py                           # eval/seed
uv run python scripts/verify_eval_dataset.py --local eval/golden      # check a local corpus (structure only)
```

All three generators are deterministic: running them again produces identical files.

# LLM providers, routing and evaluation

DocExtract sends each document to a language model with the template's JSON schema and validates what
comes back. Which models it calls, in which order, and how much it may spend per document are set in one
file, `llm.yaml`. A default ships with DocExtract, so a single API key is enough to start.

## Quick start

Set at least one provider key (in `deploy/.env` for Compose):

```sh
DOCEXTRACT_OPENAI_API_KEY=sk-…        # and/or
DOCEXTRACT_ANTHROPIC_API_KEY=sk-ant-…
DOCEXTRACT_GEMINI_API_KEY=…
```

Then run `docextract doctor`: the `llm` check makes a one-token call to every configured model and names
any that fail (bad key, retired model, no network).

**No key at all?** A self-hosted instance still processes documents, through the built-in *Fake provider*:
pages are rendered and stored, but the extracted data is empty, so every document lands in review with
`missing_required`. `doctor` warns about this, and the API shows `"meta": {"provider": "fake"}`. Cloud mode
refuses to start without a real provider.

## The default routes

| Route | Used for | Default models, in order (fallback goes down the list) |
|---|---|---|
| `classify` | `template=auto`: which template fits (page 1 only; each template described by its `description`, [templates.md](templates.md#automatic-classification)) | `gpt-6-luna` → `gemini-3.5-flash-lite` → `claude-haiku-4-5` |
| `extract` | Every document | `gpt-6-luna` → `claude-haiku-4-5` → `gemini-3.5-flash-lite` |
| `escalate` | A second attempt when a validation rule fails | `gpt-6-sol` → `claude-sonnet-5-5` → `gemini-3.8-flash` |

Entries whose provider has no key are skipped. Model IDs can be changed without editing the file:
`DOCEXTRACT_MODEL_CHEAP_OPENAI`, `…_CHEAP_ANTHROPIC`, `…_CHEAP_GEMINI`, `…_MID_OPENAI`, `…_MID_ANTHROPIC`,
`…_MID_GEMINI`. Prices (USD per million tokens) are in `pricing.yaml`; a model without a price counts as
free, which means the cost cap can't protect you from it.

## Your own `llm.yaml`

Point `DOCEXTRACT_LLM_ROUTING_FILE` (and optionally `DOCEXTRACT_LLM_PRICING_FILE`) at your files:

```yaml
providers:
  openai:
    type: openai                        # openai | anthropic | gemini | openai_compat | fake (self-host only)
    api_key_env: DOCEXTRACT_OPENAI_API_KEY   # the variable holding the key; never the key itself
  local:
    type: openai_compat                 # vLLM, Ollama, a gateway: anything speaking OpenAI Chat Completions
    base_url: http://vllm:8000/v1
    api_key_env: DOCEXTRACT_LOCAL_LLM_API_KEY  # optional for local servers
    options:
      structured_outputs: true          # false: JSON mode + the schema in the prompt, validated afterwards
      images: true                      # false for text-only models (scans then get no image)

routes:
  classify:
    - { provider: local, model: qwen3-vl-8b }
  extract:
    - { provider: local, model: qwen3-vl-32b }
    - { provider: openai, model: "${DOCEXTRACT_MODEL_CHEAP_OPENAI:-gpt-6-luna}", reasoning: none }
  escalate:
    - { provider: openai, model: gpt-6-sol, reasoning: low }

policy:
  timeout_s: 60                  # per call
  max_fallback_depth: 2          # at most 3 entries per route are tried
  per_document_cost_cap_usd: 0.05
  max_output_tokens: 16000

certified_models_only: false     # default: true in cloud, false in self-host
```

- `${DOCEXTRACT_NAME}` / `${DOCEXTRACT_NAME:-default}` read environment variables; only `DOCEXTRACT_*` names
  are allowed.
- `reasoning`: `none`, `minimal`, `low` or `medium`. OpenAI: `reasoning.effort` (GPT-6 models accept `none`,
  not `minimal`). Anthropic: `output_config.effort` for models that support effort (`none` sends nothing).
  Gemini: the thinking level. Leave it out for models without reasoning controls.
- **Fully offline**: route everything to an `openai_compat` provider on your own hardware. No document
  leaves your network.
- An empty `classify` route means `template=auto` uploads use your default template; an empty `escalate` route
  turns escalation off.

## What happens when a model fails

| Situation | What the router does |
|---|---|
| Timeout, connection error, 5xx, 429 | Retries the same model twice (after about 1 s and 3 s), then falls back to the next entry |
| Bad key, no access, retired model | No retry: falls back at once, and logs an `llm_auth_error` alert |
| Refusal, invalid request, truncated output | Falls back at once |
| Output that isn't valid JSON for the template | One repair attempt with the problems listed, then falls back |
| Many failures on one model | Its circuit breaker opens: calls skip it for 60 s, then one probe call decides (re-opens for 120 s, doubling up to 10 minutes). All workers share breaker state |
| Every model of the route unavailable | Nothing fails: the extraction goes back to `queued` and is retried after 30 s, 60 s, … up to every 15 minutes. Polling it returns `Retry-After: 30`. After 24 hours it fails with `provider_unavailable` (not charged) |
| Every model gave an unusable answer | `failed` with `extraction_failed` (not charged) |
| The per-document cost cap is reached | No more calls. Before any usable answer this fails with `extraction_failed`; afterwards the document keeps its answer (and goes to review if rules failed) |

**Escalation** is separate from fallback: when the answer is valid JSON but an `error`-severity rule fails
(for example, line items don't add up to the subtotal), the `escalate` route gets one more try with the failing
checks spelled out. The answer with fewer rule failures is kept. Turn it off per organization with
`processing.escalation = false`.

**Anthropic and large templates.** Anthropic's strict structured output accepts at most 16 nullable fields
per request, and DocExtract makes every template field nullable (a value missing from the document must
come back as `null`, never invented). Templates within the limit use strict output; larger ones (the
built-in invoice has 21) use a forced tool call whose answer DocExtract validates like any other.

## Certified models

A model should only be used in production after it passed the evaluation below on your golden set, with
field accuracy within 2 percentage points of your primary model. Mark it in `pricing.yaml`:

```yaml
openai:
  gpt-6-luna: { input: 0.10, cached_input: 0.01, output: 0.50, certified: true, eval_report: "2026-10-02 golden-v3" }
```

With `certified_models_only: true` (the default in cloud mode) DocExtract refuses to start while any route
contains an uncertified model.

## Evaluating models: `docextract eval`

```sh
docextract eval --model fake:seed                 # offline check of the harness on the seed fixtures
docextract eval --model openai:gpt-6-luna         # one model on the extract route (real calls, real cost)
docextract eval --cases eval/golden --json > report.json
docextract eval --fail-under 0.95                 # exit 1 when field accuracy is below 95 % (CI gate)
```

It runs the pipeline directly (no database, no queue) and prints field accuracy, line-item recall and
precision, validation pass rate, auto-completion rate, cost per 1,000 pages and p50/p95 latency. Cases are
directories with `document.<pdf|jpg|png|webp|heic>`, `expected.json` and optionally `template.json` /
`case.json` — see `eval/README.md`. The shared benchmark ships in `eval/benchmark/` (16 fictional, hand-checked
cases: born-digital PDFs, handwriting, camera defects); put your real documents in `eval/golden/` (never
committed); `eval/seed/` holds the offline self-test cases.

## Processing settings per organization

In `organizations.settings.processing` (Settings → Processing in the dashboard):

| Setting | Values | Default |
|---|---|---|
| `default_template` | a template key, or `auto` | `invoice` |
| `review_mode` | `auto` (review when rules fail or required fields are missing), `always`, `never` | `auto` |
| `escalation` | `true` / `false` | `true` |
| `classify_fallback` | `default_template` / `not_a_document` — what `auto` does when no template fits | `default_template` |
| `classify_templates` | the template keys `auto` may pick; absent: every published template | absent |

Instance-wide: `DOCEXTRACT_PIPELINE_ORG_CONCURRENCY` (documents of one organization processed at the same
time, default 10; plans set it from the billing milestone) and `DOCEXTRACT_WORKER_CONCURRENCY` (jobs per
worker process, default 4).

## Your organization's own keys

Settings → LLM keys (owners and admins, `security:manage`): an organization can use its own OpenAI, Anthropic or
Gemini account. A key is tested with one tiny call to a model the routes use before it is saved, stored encrypted
(`llm_credentials`, rotated by `docextract rotate-keys`) and shown back as its last four characters. For OpenAI an
optional base URL points at a compatible gateway or proxy serving the same models; it must resolve to public
addresses (in the cloud; self-hosted instances also allow private networks) — checked when saved and again on every
connection, which goes to the checked address, so a name that later resolves elsewhere is refused (§17).

- The organization's key is used for **every route entry of that provider type**, with the same models — also
  entries the instance has no key for. Entries of other providers still use the instance's keys…
- …unless **use only our keys** is on: then documents never go through the instance's provider accounts, and a
  route none of the organization's keys covers fails at once with `provider_unavailable` (in the cloud the BYO-LLM
  add-on keeps this on, [billing.md](billing.md#the-byo-llm-add-on)).
- Calls on an organization's key never trip the shared circuit breakers (a revoked customer key doesn't take a
  provider out for everyone); only the operator's kill-switch stops them. They are marked `byo` in `llm_calls`, and
  their cost is kept apart (`usage_daily.byo_llm_cost_usd`): it still counts toward the per-document cost cap, but
  not toward the instance's spend metric or the operator's margins.
- Available on every self-hosted instance; in the cloud with the BYO-LLM add-on or the Enterprise plan.

## Monitoring

- **Metrics**: set `DOCEXTRACT_METRICS_PORT` (for example `9100`) and scrape `http://<container>:9100/metrics`.
  Every role serves its own. Useful series: `docextract_llm_calls_total{status,error_class}`,
  `docextract_llm_cost_usd_total`, `docextract_llm_breaker_state`, `docextract_llm_fallbacks_total`,
  `docextract_extractions_finished_total{status,failure_code}`, `docextract_queue_jobs{queue,status}` (from
  the scheduler — the autoscaling signal), `docextract_http_requests_total{route,status}`.
- **Traces**: set the standard `OTEL_EXPORTER_OTLP_ENDPOINT` (and any other `OTEL_*` variables) to export
  OpenTelemetry traces over OTLP/HTTP: one span per HTTP request, per pipeline stage and per LLM call.
- Every call is also a row in `llm_calls` (provider, model, attempt, fallback depth, tokens, latency, cost,
  prompt version).

## Data sent to providers

Page images (JPEG, at most 2,000 px on the long edge; text pages also as a smaller image), the text layer of
born-digital PDFs, the template's field descriptions and instructions, and the schema. OpenAI requests are
sent with `store: false`. Use provider zero-retention options where your contract offers them, or a local
model for documents that must not leave your network. Providers' terms and the Cloud's subprocessors:
[subprocessors.md](subprocessors.md).

The nightly workflow `.github/workflows/nightly-eval.yml` runs each provider's cheap model on `eval/benchmark/`
when its key is configured as a repository secret, and opens an `eval-regression` issue below the accuracy floor
(`EVAL_FAIL_UNDER`, default 0.8).

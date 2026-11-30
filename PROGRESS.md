# DocExtract — Progress

The whole architecture, divided into phases. Each phase groups milestones from ARCHITECTURE.md §20;
each milestone is built in its own session on its own branch (`m<N>-<slug>`) and merged by PR.
Every deliverable lists the test or check that proves it. Decisions referenced as `D-0xx` are in
`CLAUDE.md` → Decisions log.

Legend: ✅ done · 🟡 in progress · ⬜ not started · ⏸ deferred (reason noted)

## Roadmap at a glance

| Phase | Goal | Milestones | Status |
|---|---|---|---|
| **1. Platform foundation** | Runnable skeleton, tenancy isolation, identity | M1 Foundation ✅ · M2 Identity & orgs ✅ | ✅ |
| **2. Extraction engine** | Headless product: upload → storage → pipeline → LLM router → webhooks | M3 Storage & ingest ✅ · M4 Pipeline & LLM router ✅ · M5 Webhooks ✅ | ✅ |
| **3. Product UI** | Review workflow and template authoring in the dashboard | M6 Dashboard core ✅ · M7 Templates UI ✅ | ✅ |
| **4. Commercial & insight** | Cloud billing, customer analytics, operator admin | M8 Billing (`ee/`) ✅ · M9 Dashboards ✅ | ✅ |
| **5. Distribution & launch** | Self-host packaging, enterprise features, hardening, Cloud | M10 Self-host packaging & EE ✅ · M11 Hardening & Cloud ✅ | ✅ |

---

## Phase 1 — Platform foundation

### M1 Foundation ✅ (branch `m1-foundation`, PR #1 — merged)

Exit: repo matches §4; `make test` green; `docker compose up` works from a clean clone; CI green
including the ee-removed community job; React shell served by FastAPI in production mode.

- ✅ **Docs & skeleton** — `CLAUDE.md` (stack, layout, commands, conventions, decisions log),
  `PROGRESS.md`, `LICENSE` (verbatim AGPL-3.0), `LICENSE-EE` placeholder (requires legal review),
  `.gitignore` (`.env`, `eval/golden/`, data), §4 directories. *Proof: review.*
- ✅ **uv workspace** — root workspace (`backend`, `ee`), `docextract` console script, `ee` entry
  point, `plugins.py` loader, ruff ban on `docextract_ee` imports in core.
  *Proof: `uv lock --check`; `test_plugins.py`; `test_core_never_imports_ee`.*
- ✅ **Settings** — one `Settings` object, `DOCEXTRACT_` prefix, fail-fast validation (secret
  length, HTTPS base URL except localhost, dev-insecure keys refused in cloud mode).
  *Proof: `test_config.py`.*
- ✅ **App factory** — `/v1` + `/api/internal` routers (internal excluded from the public spec),
  `X-Request-Id` on every response, Appendix A.2 error envelope, structlog JSON logs, security
  headers (CSP, HSTS, nosniff, frame-ancestors), `/healthz`, `/readyz`, `/api/internal/meta`.
  *Proof: `test_app.py`.*
- ✅ **Decimal-safe JSON** — orjson response class + JSONB codec with `parse_float=Decimal`.
  *Proof: `test_json.py` (`12.50` byte-exact through HTTP → JSONB → HTTP; NaN rejected).*
- ✅ **Database layer** — async engine (asyncpg), UUIDv7 PKs, public-ID codec, `tenant_session`,
  explicit admin session. *Proof: `test_ids.py`, `test_db.py`.*
- ✅ **Alembic baseline + RLS** — role grants, `app_current_org_id()`, `enable_tenant_rls()` helper,
  `organizations` with RLS, vendored Procrastinate schema.
  *Proof: `test_migrations.py` (upgrade head, no model drift); `test_rls.py` (unscoped query sees
  only its own org; unset org sees nothing; app role has no BYPASSRLS and owns nothing; every
  tenant table has RLS enabled + forced).*
- ✅ **Job queue** — Procrastinate app, `JobQueue.defer_in_tx`, heartbeat periodic task, worker /
  scheduler runners, graceful shutdown. *Proof: `test_queue.py` (rollback → no job; commit → a real
  worker runs it).*
- ✅ **CLI** — `api | worker | scheduler | all | migrate | create-admin | doctor | eval`
  (`create-admin`, `eval` are stubs until M2/M4). *Proof: `test_cli.py`.*
- ✅ **doctor** — pluggable checks: config, DB (app + admin), migrations at head, RLS role sanity,
  tenant tables RLS, Procrastinate schema, Tesseract + OSD. *Proof: `test_doctor.py`.*
- ✅ **Frontend shell** — Vite + React + TS strict, TanStack Router + Query, Tailwind v4, shadcn/ui,
  app shell, login page (UI only, D-007), generated client from `openapi/internal.json`.
  *Proof: ESLint, Prettier, `tsc`, Vitest.*
- ✅ **SPA serving** — FastAPI serves `frontend/dist` with deep-link fallback and immutable asset
  caching; API 404s stay JSON. *Proof: `test_spa.py`.*
- ✅ **OpenAPI export** — `openapi/public.json` + `openapi/internal.json`, generated TS client.
  *Proof: CI drift check (`make openapi && git diff --exit-code`).*
- ✅ **Docker image** — multi-stage (Node → uv → python:3.12-slim), Tesseract + OSD, UID 10001,
  read-only-root compatible, `EDITION=community` build arg. *Proof: CI `docker` job runs it with
  `--read-only --tmpfs /tmp`, `migrate`, `doctor`, `/healthz`, SPA, non-root assertion.*
- ✅ **Compose** — self-host file, dev overlay (hot reload, Vite, Mailpit), root `compose.yaml`,
  Postgres init script creating both roles, test Postgres file. *Proof: `make smoke`; CI `compose` job.*
- ✅ **Makefile** — setup, dev, down, test(-backend/-frontend/-community/-docker), lint, fmt,
  typecheck, openapi, migrate, smoke, audit. *Proof: CI calls the same targets.*
- ✅ **CI** — SHA-pinned actions: backend, community (ee deleted), frontend, docker, compose,
  supply chain (`uv lock --check`, pip-audit, `npm audit --omit=dev`, licence list, coverage
  gate per package); Dependabot with 3-day cooldown. *Proof: green run on the M1 PR.*

Deferred out of M1 (by plan): oasdiff breaking-change gate (M3), doctor storage probe (M3), doctor
LLM pings + OpenTelemetry/Prometheus (M4), Recharts + Playwright (M6).

### M2 Identity & orgs ✅ (branch `m2-identity`, PR #2 — merged)

Decisions: D-013, D-024 (matrix approved, open signup, `qrcode`).

- ✅ Role → permission matrix proposed and approved (D-024)
- ✅ Envelope encryption (AES-256-GCM data key per record, wrapped by `ENCRYPTION_MASTER_KEY`), `docextract rotate-keys`,
  doctor `encryption` check. *Proof: round-trip, tamper, wrong-context and rotation tests (`test_security`, `test_rotation`).*
- ✅ Migration 0002: users, user_identities, user_tokens, sessions, memberships, invitations, api_keys, audit_log,
  rate_limits; RLS everywhere (`app.org_id` + `app.user_id`); narrow `SECURITY DEFINER` lookups returning ids only (D-004).
  *Proof: deliberately unscoped query per table sees only its own tenant/user; definer functions are id-only,
  `search_path`-pinned, not executable by PUBLIC; models ↔ migrations check.*
- ✅ Accounts: register, verify email, login/logout, forgot/reset/change password (argon2id), enumeration-safe responses,
  login throttling (20/min per IP, 10 failures/15 min per email). *Proof: API tests incl. identical responses and 429s.*
- ✅ Sessions: `__Host-dx_session` (`Secure; HttpOnly; SameSite=Lax`), token stored hashed, idle 12 h / absolute 30 d,
  rotation on login, other sessions revoked on password change/reset, list/revoke own sessions.
  *Proof: cookie-flag test, expiry tests with a controlled clock.*
- ✅ CSRF: `X-CSRF-Token` (session-bound double submit) on every unsafe `/api/internal` route.
  *Proof: test enumerates every internal route and asserts 403 without the token.*
- ✅ TOTP 2FA: setup (QR), enable, login challenge, replay protection, 10 recovery codes, disable; secret encrypted.
  *Proof: fixed-clock TOTP tests.*
- ✅ OIDC (Google, Microsoft, generic; env-configured) via Authlib + joserfc: PKCE + state + nonce, identity linking rules.
  *Proof: in-process mock provider (`test_oidc`, 25 tests) — happy path, bad state, bad nonce, wrong audience/azp/issuer,
  expired token, forged signature, key rotation, unverified email, Microsoft multi-tenant + `xms_edov`, 2FA step.*
- ✅ Orgs: create, list mine, rename/slug, `X-DocExtract-Org`, `require_permission` (onboarding UI with the frontend).
  *Proof: every role × permission test; cross-org header → 404.*
- ✅ Memberships + invitations: role changes, removal, leave, owner rules (last owner, admins can't touch owners),
  invite/resend/revoke/accept (email match, 7-day expiry, accept-as-new-user). *Proof: API tests.*
- ✅ API keys `dx_live_` / `dx_test_`: prefix + SHA-256, shown once, constant-time compare, scopes, `last_used_at`
  ≤ 1/min, revoke; `/v1` auth dependency (401 `invalid_api_key`, 403 `key_revoked` / `insufficient_scope`). *Proof: tests.*
- ✅ Audit log: org and user security events, list endpoint (owner/admin); append-only for the app role. *Proof: tests.*
- ✅ Email: smtp / ses (= SMTP) / console backends, `email` queue tasks generate tokens at send time; Mailpit in dev.
  *Proof: backend tests + worker round trip.*
- ✅ CLI `create-admin` (+ `--demo`: demo org, `owner@example.com` / `password`, live key printed once; D-013 guard).
  Built-in templates join the demo seed in M3/M4, plans in M8. *Proof: CLI tests; run in the dev stack.*
- ✅ Frontend: login (password, 2FA step, OIDC buttons), register, verify email, forgot/reset password, accept invitation,
  onboarding, `/o/$slug` routes + org switcher, account page (profile, password, 2FA, sessions), CSRF + org headers in
  the generated client. *Proof: 27 Vitest tests over the real route tree (Playwright login flow in M6).*
- ✅ OpenAPI specs regenerated; licences; docs (`docs-site/roles.md`, `docs-site/authentication.md`).
- ✅ End-to-end on the dev stack (`docker compose up`): demo seed, doctor all green, register → Mailpit link → verify →
  login → create org → invite → accept as new user → role checks → 2FA with recovery code → cross-org 404.

## Phase 2 — Extraction engine

### M3 Storage & ingest ✅ (branch `m3-storage-ingest`, PR #8)

Decisions: D-014, D-016, D-020, D-026 (python-multipart, redis-py, all-nullable schema, org default template), D-027 (build notes).
Exit: a live API key can upload a PDF/image through `/v1`, the file lands in the configured BlobStore under the §8.3
key layout, an `extractions` row + `process_extraction` job are written in one transaction, and every read/list/
delete/approve/templates/usage endpoint works with RLS, idempotency and rate limits; Scalar at `/docs`; CI gates
breaking changes to `openapi/public.json`.

- ✅ **Dependencies** — obstore, pypdfium2, python-multipart, redis (licences listed).
  *Proof: `check_licences.py`, `test_supply_chain.py`, `uv lock --check`, pip-audit clean.*
- ✅ **BlobStore** — protocol (§8.1 + `ping`) with `put_stream` / `get_stream` / `get_bytes` / `delete_prefix` /
  `signed_get_url` / `healthcheck`; `file://` store (atomic fsynced writes, attribute sidecars, HMAC-signed
  `/files/<token>`, sandboxed, `attachment` for originals) and obstore S3 / GCS / Azure (`STORAGE_OPTIONS_JSON`,
  presigning via `STORAGE_PUBLIC_ENDPOINT`, D-014); key layout helpers (`storage/keys.py`).
  *Proof: `test_storage.py` (48) — one contract suite against local and S3 (SeaweedFS); GCS/Azure construction +
  offline presigning with generated credentials; unsafe keys refused; `/files` tamper/expiry/purpose/traversal/per-IP limit.*
- ✅ **Storage health** — doctor `storage` probe (write/read/delete), `/readyz` storage check, 503 `storage_unavailable`,
  CSP `img-src` gains the storage origin. *Proof: `test_storage.py` (doctor, readyz, CSP), upload test with a broken store.*
- ✅ **Compose S3 profile** — `deploy/docker-compose.s3.yml` (SeaweedFS, `weed mini`, credentials required) overlaying
  either stack; SeaweedFS + Valkey in `deploy/docker-compose.test.yml`; CI starts SeaweedFS with `docker run` (D-020).
  *Proof: S3 suite green locally; dev stack on SeaweedFS end to end (below).*
- ✅ **Template model** — Appendix B definition (Pydantic; ≤ 80 fields, depth ≤ 3, enum ≤ 100, description ≤ 300,
  instructions ≤ 2,000, rule references checked), meta-schema `templates/template.schema.json`, built-in
  `templates/builtin/invoice.json` upserted by `docextract migrate` (new version on change, archive on removal).
  *Proof: `test_templates.py` (limits, meta-schema drift, sync idempotent/versioning/archiving, visibility).*
- ✅ **Compiler** — definition → portable schema (§10.2/B.3): closed objects, all keys required, every field nullable
  (D-026), money/number → number, format hints in descriptions, no `pattern`/`format`/`$ref`/`oneOf`.
  *Proof: `test_templates.py` (invoice output, portable-subset checker rejects the rest).*
- ✅ **Rules engine** — conform / normalize / validate: all nine B.4 rules, format checks (dates, ISO 4217, enums),
  `missing_required`, review policy, exact Decimal arithmetic; shared vectors `templates/rule_tests.json` (43 rule
  cases + format + missing-required). *Proof: `test_rules.py` runs every vector.*
- ✅ **Migration 0003** — `templates`, `template_versions` (built-ins readable by all orgs, D-004), `extractions`,
  `extraction_results`, `idempotency_keys`; forced RLS on all; SECURITY DEFINER purge of expired idempotency keys.
  *Proof: `test_rls.py` (every tenant table), `test_extractions_api.py` (unscoped query per new table),
  `test_templates.py` (app role can't write built-ins), `test_migrations.py` (models ↔ migrations).*
- ✅ **Upload** `POST /v1/extractions` — python-multipart push parser streaming into `BlobStore.put_stream`, SHA-256 and
  the 20 MB cap while streaming, magic-byte sniffing (PDF/JPEG/PNG/WEBP/HEIC), file-name sanitising, PDF page count under
  the PDFium lock (> 10 → 422; encrypted/corrupt → 1 page, D-014), form fields validated, `webhook_url` refused until M5,
  orphan blobs removed on any failure (D-020). *Proof: `test_extractions_upload.py` (40) — oversize at 20 MB + 1 byte,
  spoofed MIME, unsupported types, 11 pages, encrypted/corrupt PDFs, every bad field, storage down → 503, blob cleanup;
  `test_ingest_units.py` (sniffing, multipart reader incl. a regression test, PDF probe, file names).*
- ✅ **Credits + enqueue** — core `billing/credits.py` (`NoopCredits`: unlimited; 402 path wired), test-key cap 50
  pages/day per org, `process_extraction` (acknowledged no-op until M4) deferred in the same transaction as the row.
  *Proof: enqueue failure → no row, no blob; refused reservation → 402, nothing stored; cap per org, resets next UTC day;
  a real worker consumes the job.*
- ✅ **Read endpoints** — `GET /v1/extractions/{id}` (A.1 shape, `Retry-After: 3` while running, corrected result wins),
  `GET /v1/extractions` (cursor pagination; status/template/date filters), `DELETE` (purge prefix + results, tombstone,
  404 after), `POST …/approve` (optional corrected data conformed + validated, audited), `GET …/pages/{n}` (404 until M4,
  D-014), `GET /v1/templates` + `/{key}` (compiled schema, version pin), `GET /v1/usage` (Noop: unlimited, calendar month
  UTC). *Proof: `test_extractions_api.py` (19) — cross-tenant 404 on every route, scopes per endpoint, money exact.*
- ✅ **Idempotency** — `Idempotency-Key` per org, 24 h: same file → replay (`Idempotent-Replayed: true`), different →
  409; concurrent duplicates → one extraction, losers' blobs removed; expired keys reusable and purged every 10 min.
  *Proof: replay / conflict / race / expiry / purge-function tests.*
- ✅ **Rate limits** — per-org buckets (120/min, uploads 30/min, `GET /{id}` 600/min), 20/min per IP without a valid key,
  `RateLimit-*` on every `/v1` response (errors too), 429 + `Retry-After`; Valkey backend (redis-py, fails open).
  *Proof: `test_extractions_api.py` against Postgres and Valkey, outage fail-open test.*
- ✅ **Docs + contract** — Scalar at `/docs` (vendored, SHA-512-pinned) over `/v1/openapi.json`; public spec with bearer
  security and no FastAPI 422s; CI workflow `api-contract` (oasdiff `breaking`, skipped by the `api-breaking` label) +
  `make api-diff`. *Proof: `test_docs.py`; oasdiff verified locally (additive passes, removed path fails).*
- ✅ **Docs-site** — `docs-site/api.md` (quick start, idempotency, rate limits, errors), `docs-site/storage.md`.
- ✅ **End to end** on `docker compose -f compose.yaml -f deploy/docker-compose.s3.yml up` (arm64 image): demo seed →
  curl upload (202, rate-limit headers) → idempotent replay → GET (poll bucket, `Retry-After`, `12.50` exact) →
  templates, usage → object at `org_…/ext_…/original.pdf` in SeaweedFS → doctor all green on S3 → DELETE → 404;
  `/docs` rendered in headless Chrome. `make smoke` green.

Deferred / follow-ups: periodic orphan-blob sweep (D-020; delete-on-failure is in place) → M4 with the pipeline's
storage writes; template `regex` rules run Python `re` on built-in patterns only — decide ReDoS protection before custom
templates (M7); per-org BYO storage (M10); Scalar's font console noise (blocked by CSP, harmless).

### M4 Pipeline & LLM router ✅ (branch `m4-pipeline-llm-router`, PR #9)

Decisions: D-015, D-019, D-020, D-028 (kickoff: Anthropic strict-if-it-fits, prometheus-client + OTel traces,
auto-route to Fake without a provider in self-host), D-029 (build notes, model IDs).
Exit: a queued extraction is processed end to end by a worker — preprocessing, (classification), extraction through
the router with fallback/breakers/budget, validation, escalation, decision — and persisted in one transaction; page
images are served; `docextract eval` prints the §16 metrics on the seed fixtures; doctor pings providers; metrics and
traces are exported.

- ✅ **Dependencies** — Pillow, pi-heif, pytesseract, PyYAML, `openai` 3.x, `anthropic` 1.x, `google-genai` 2.x,
  prometheus-client, OpenTelemetry (api, sdk, OTLP/HTTP exporter); transitive `httpx2` noted.
  *Proof: `check_licences.py` (76 direct deps), `test_supply_chain.py`, pip-audit + npm audit clean.*
- ✅ **Migration 0004** — `llm_calls`, `usage_daily`, `field_corrections` (tenant RLS), `provider_health` (shared breaker
  state), extraction columns (`rendered_pages`, `classification`, `llm_cost_usd`, `unavailable_since`),
  `extraction_results.fallback_depth`, SECURITY DEFINER `live_extraction_ids()` for the orphan sweep.
  *Proof: `test_rls.py`, `test_migrations.py` (models ↔ migrations), `test_pipeline.py` (RLS on the new tables).*
- ✅ **LLM configuration** — `llm/llm.yaml` (`providers:` block, routes, policy, `certified_models_only`) and
  `llm/pricing.yaml` (model IDs + prices from the providers' docs, 2026-09-29, `certified` + `eval_report`),
  `${DOCEXTRACT_*}` interpolation, unconfigured providers dropped, Fake auto-route in self-host / refusal in cloud.
  *Proof: `test_llm_config.py` (13).*
- ✅ **Schema translation** — OpenAI (strict), Anthropic (strict when ≤ 16 union / ≤ 24 optional parameters, else a forced
  tool, D-028), Gemini (nullable enum → `anyOf`), OpenAI-compatible (json_schema or JSON mode).
  *Proof: `test_schema_translate.py` (8) on every built-in template.*
- ✅ **Provider adapters** — OpenAI (Responses API, `store: false`), Anthropic (Messages; tool input parsed from the raw
  body so money keeps its digits), Gemini (google-genai, AFC off), OpenAI-compatible (Chat Completions), Fake
  (scripted / canned by document hash / all-null); SDK retries off. *Proof: `test_providers.py` (35) against mocked
  HTTP — request shape, images + detail, reasoning mapping, usage, refusal/truncation, every status → error class.*
- ✅ **Router** — fallback chain (≤ `max_fallback_depth`), 2 in-provider retries (1 s, 3 s ± 25 %) for transient errors
  only, one repair on invalid output, per-document cost cap, escalation separate, `llm_calls` records.
  *Proof: `test_router.py` (14) — timeout → fallback; three providers down → `unavailable`; auth error skips retries and
  alerts; schema-invalid → repair → fallback; cost cap stops fallback; open breaker skips.*
- ✅ **Circuit breakers** — open on 5 consecutive failures or ≥ 50 % errors over the last 20 calls in 60 s (≥ 10 calls),
  open 60 s, one half-open probe across workers, re-open 120 s doubling to 10 min, `provider_health` shared.
  *Proof: `test_breakers.py` (9) — open / half-open / close, doubling, window expiry, two workers converge through
  Postgres, exclusive and reclaimable probe, database-down fallback.*
- ✅ **Preprocessing** — PDF (encrypted / corrupt / > 10 pages, text-layer quality incl. PUA/control chars, render
  200 DPI with long edge ≤ 2,000 px), images (60 MP cap, EXIF transpose, HEIC via pi-heif, Tesseract OSD at
  confidence ≥ 2.0, JPEG 85), route text / image / mixed. *Proof: `test_preprocess.py` (20) on the seed fixtures,
  a mixed PDF, odd page sizes, EXIF, HEIC, 60 MP, rotated photo (Tesseract).*
- ✅ **Pipeline** — Appendix C.1 end to end; prompts `system_001.md` / `classify_001.md` (`prompt_version` 1, untrusted
  template text and page text delimited); persist in one transaction (results, status, `llm_calls`, `usage_daily`,
  field-correction baselines, credits commit/release). *Proof: `test_pipeline.py` (31) — born-digital / scan / comma
  decimals / credit note, fallback reported, injection caught + escalation recovers, review modes, missing required,
  classification (pick, low confidence, `not_a_document`), every failure code, cost cap, money exact on the wire.*
- ✅ **Worker robustness** — per-org slots (advisory locks on a dedicated connection, else +15 s), unavailability
  re-defer with backoff up to 24 h then `provider_unavailable`, infrastructure errors → `queued` + Procrastinate retry
  (3 runs) then `extraction_failed`, cancellation → requeue with a new job, 10-min deadline, duplicate jobs re-check at
  stale time, scheduler retries stalled jobs and publishes queue depth. *Proof: `test_pipeline.py` (outage, recovery,
  retries, cancellation, deadline, idempotent claim, busy claim, slots, delete mid-run; a real Procrastinate worker),
  `test_observability.py` (stalled-job task, queue depth).*
- ✅ **Page images** — `GET /v1/extractions/{id}/pages/{n}` → 302 to a five-minute signed URL (503 when storage is down).
  *Proof: `test_pipeline.py` (redirect + fetched JPEG, 404 beyond the document); oasdiff: additive.*
- ✅ **Orphan-blob sweep** (deferred from M3, D-020) — hourly; `BlobStore.list_folders`, UUIDv7 age > 1 h,
  `live_extraction_ids()`. *Proof: `test_storage.py` on local and S3 (SeaweedFS).*
- ✅ **Eval** — `docextract eval` (`--cases`, `--route`, `--model provider:model`, `--no-escalation`, `--limit`, `--json`,
  `--fail-under`); eight synthetic seed cases in `eval/seed/` from `scripts/make_seed_fixtures.py`, each with canned
  Fake answers. *Proof: `test_eval.py` (4): 100 % field accuracy / recall / precision, 1/1 expected failure, the
  injection case escalated; string amounts and row order in scoring; CLI exit codes.*
- ✅ **Doctor + observability** — doctor `llm` check (config errors fail, no provider warns, 1-token ping per distinct
  model); `/metrics` on `DOCEXTRACT_METRICS_PORT` in every role (HTTP by route template, LLM calls/cost/tokens,
  breakers, extractions, pages, queue depth); OTLP traces (HTTP, pipeline stages, LLM calls).
  *Proof: `test_doctor.py`, `test_observability.py` (7).*
- ✅ **Docs** — `docs-site/llm.md` (keys, routes, local models, failure behaviour, certification, eval, org processing
  settings, monitoring, data sent), `docs-site/api.md` (processing, failure codes, page images), `eval/README.md`.
- ✅ **End to end** on `docker compose up` (dev image, no provider key → Fake with canned seed answers): four seed
  documents uploaded with curl → `completed` (text route, `165.20` exact), `needs_review` (injection caught by
  `totals_add`), rotated photo `completed` (upright page image served via the redirect), encrypted → `failed`
  `pdf_encrypted`; doctor all green except the expected dev-secrets and no-provider warnings; `/metrics` inside the
  container; `docextract eval` in the container. Runtime image read-only: migrate, doctor, eval. `make smoke` green.

Deferred / follow-ups: nightly eval against certified models in CI (needs a golden set and provider keys as secrets;
M11); BYO LLM keys (`llm_credentials`, M10); org processing settings UI + FakeProvider banner (M6); the other three
built-in templates (M7); webhook deliveries join the persist transaction (M5); `usage_daily` backfill and dashboards
(M9); ReDoS protection for custom `regex` rules (M7, from M3). No real-provider call was made in this session (no API
keys): the adapters are verified against the documented request/response shapes with mocked HTTP; run
`docextract doctor` with keys set to confirm each model answers.

### M5 Webhooks ✅ (branch `m5-webhooks`)

Decisions: D-016, D-031 (kickoff: `DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS` opt-in for LAN receivers, per-request
`webhook_url` replaces the default endpoint, auto-disable counts failed deliveries, 24 h secret-rotation overlap),
D-032 (build notes).
Exit: every extraction event reaches the organization's endpoints signed (A.4), through an SSRF-safe sender, with the
retry schedule, auto-disable, delivery log, resend and test event; endpoints are managed through the internal API.

- ✅ **Migration 0005** — `webhook_endpoints` (encrypted secret + previous secret for the overlap, `is_default` unique
  per org, events, enabled, consecutive failures), `webhook_deliveries` (url, nullable endpoint, kind, event id,
  payload, status, attempts, next attempt, last status / error / 1 KB response snippet); RLS; both secret columns in
  `rotate-keys`; SECURITY DEFINER purge of finished deliveries after 30 days (daily task).
  *Proof: `test_migrations.py`, `test_rls.py`, `test_webhooks.py` (RLS on both tables, key_status, purge).*
- ✅ **Signing** — `X-DocExtract-Timestamp`, `X-DocExtract-Signature: v1=<hex HMAC-SHA256(secret, ts + "." + body)>`
  (`v1=<new>,v1=<old>` during the 24 h rotation overlap), plus `X-DocExtract-Event` / `X-DocExtract-Delivery`.
  *Proof: `test_webhook_signing.py` and `frontend/src/test/webhook-signature.test.ts` check one fixed vector with
  independent Python and Node implementations (the Node one is the documented receiver).*
- ✅ **SSRF guard** — https only (http only with the private-network opt-in), no credentials, every resolved address
  checked (private, loopback, link-local, CGNAT, multicast, reserved, broadcast, IPv4 inside IPv6 — mapped / 6to4 /
  Teredo / NAT64 — and cloud metadata, always), connection pinned to the checked IP (TLS verified for the hostname
  via SNI), no keep-alive, no redirects, no proxies from the environment. *Proof: `test_webhook_ssrf.py` (61 — every
  blocked range with and without the opt-in, mixed DNS answers, pinning, redirects, timeout, snippet),
  `test_webhooks.py` (a real TLS receiver reached by hostname with a throwaway CA; the same host refused once it
  resolves privately).*
- ✅ **Delivery** — `webhooks.deliver` task: POST, 10 s timeout, any 2xx = success; retries +1 m, +5 m, +30 m, +2 h,
  +6 h as scheduled jobs; endpoint disabled after 50 consecutive failed deliveries (audited); disabled / deleted
  endpoints cancel pending deliveries; metrics per event and outcome. *Proof: `test_webhooks.py` (schedule to the
  second, auto-disable + re-enable, redirects, cancellations, a real Procrastinate worker).*
- ✅ **Events** — `extraction.completed` / `needs_review` / `failed` in the pipeline's persist transaction,
  `extraction.approved` in the approval transaction; per-request `webhook_url` replaces the default endpoint (signed
  with its secret, D-016/D-031) and is SSRF-checked at upload. *Proof: `test_webhooks.py` (override, approval, upload
  rules).*
- ✅ **Internal API** — `/api/internal/org/webhooks`: list, create (secret in the response; first endpoint becomes the
  default), get, update (events, URL, enable/disable, default), delete, reveal secret (audited), rotate, test event,
  delivery log (filters, cursor) + detail, resend; `webhooks:manage`. *Proof: `test_webhooks.py` (403 for reviewers,
  CSRF, cross-org 404, audit rows, secret encrypted at rest).*
- ✅ **Docs** — `docs-site/webhooks.md` (events, payload, verification in Python / Node / PHP with the test vector,
  retries and duplicates, disabling, rotation, per-upload URLs, SSRF rules and the private-network setting), API guide,
  `.env.example` + Compose.
- ✅ **End to end** on `docker compose up` with `DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS=true`: demo owner signs in
  → creates an endpoint on the host (`http://host.docker.internal:18999/…`, becomes default; a metadata URL is
  refused) → curl upload with metadata → worker → `extraction.completed` received on the host, signature verified with
  the endpoint secret, A.4 body → delivery log `succeeded`. `make smoke` green.

Deferred / follow-ups: webhooks UI (M6); an email to admins when an endpoint is auto-disabled (audit + log for now);
per-plan limits on endpoints (M8).

## Phase 3 — Product UI

### M6 Dashboard core ✅ (branch `m6-dashboard-core`)

Decisions: D-017, D-033 (kickoff: XlsxWriter for XLSX export, re-run in place, re-run route = LLM route
`extract`/`escalate`, retention 30 days by default with "keep forever" allowed on self-host), D-034 (build notes).
Exit: a signed-in member works the whole document lifecycle in the dashboard — upload, watch it process, review
(page viewer + generated form + line items + live server-side validation), save, approve, re-run, delete, export — and
manages API keys, webhooks, members and processing/retention settings; Playwright proves login → upload → review →
approve against a real server.

- ✅ **Migration 0006** — extraction runs (`extractions.run`, `extraction_results.run`, `llm_route`, `run_llm_cost_usd`),
  `search_text`, `purged_at` (+ partial retention index); SECURITY DEFINER `retention_due_extractions()` (ids only).
  *Proof: `test_migrations.py` (models ↔ migrations), `test_rls.py`.*
- ✅ **Shared actions** — approve / correct / re-run / delete in `extractions/actions.py`, used by `/v1` and the dashboard;
  the pipeline appends results to the current run, can run the `escalate` route directly, bills pages across runs and
  caps LLM cost per run. *Proof: the existing `/v1`, pipeline and webhook suites unchanged and green; re-run tests below.*
- ✅ **Wire format (D-017)** — `number`/`money`/`integer` values (and every other Decimal) as decimal strings on the
  internal API, accepted back as strings or numbers. *Proof: `test_wire_round_trip` (19-digit amounts, exponents,
  integers beyond 2^53, bad input left for `conform`); Vitest checks the SPA never turns them into numbers.*
- ✅ **Internal documents API** — list (status/template/source/date/search, cursor, oldest-first queue order), detail
  (typed template definition, current result, machine result, run history), activity, signed file links (`/files`: an
  `<img>` can't send the org header), dashboard upload, save correction, `/api/internal/validate`, approve, re-run
  (template / version / route, new reservation, webhooks again), delete. *Proof: `test_dashboard_api.py` (16) —
  review flow end to end through a real pipeline run, reviewer vs developer permissions, cross-org 404 on every route,
  re-run lifecycle (escalate route used, history kept, billing doubled; a failed re-run releases only its pages).*
- ✅ **Export** — CSV (stdlib, BOM, formula-injection guard, money verbatim) and XLSX (XlsxWriter constant-memory, one
  sheet per array of objects), selected ids or every match (≤ 10,000), audited. *Proof: both parsed back in tests
  (XLSX read from its XML), the injection guard, the limit, the union layout.*
- ✅ **Overview + settings + templates API** — period usage + zero-filled 30-day `usage_daily` trend + review-queue /
  in-progress counts; processing settings (default template, review mode, escalation, classification fallback) and
  retention (`null` = forever on self-host), audited; read-only templates with published versions for pickers.
  *Proof: `test_overview`, `test_processing_and_retention_settings`, `test_templates_for_pickers`.*
- ✅ **Retention** — hourly purge (files detached, deleted, then results nulled and `purged_at` set; running documents
  skipped; a storage failure is retried next hour); `purged_at` on the public API (oasdiff: additive).
  *Proof: `test_storage.py` on local and S3 (SeaweedFS), `test_retention_purges_files_and_data` (API views after purge).*
- ✅ **FakeProvider banner** — `/api/internal/meta` reports `llm: {fake, escalate}`. *Proof: `test_meta_reports_the_llm_setup`,
  Vitest banner tests.*
- ✅ **Frontend** — overview (Recharts trend), documents (URL-backed filters, search, selection, CSV/XLSX export), review
  screen (page viewer with zoom/rotate/thumbnails, generated form with nested objects and a line-item grid, checks with
  failing fields highlighted, live server-side validation, changes view, JSON as the API returns it, activity, save /
  approve / re-run / delete), review queue (J/K/Enter; A/E/J/K/Esc in a document), upload playground (drag and drop,
  template, metadata, live status), API keys, webhooks (endpoints, reveal/rotate secret, test event, delivery log with
  response snippet and resend), settings (organization, members, invitations, processing, retention, audit log),
  permission-aware navigation, dark mode. *Proof: 54 Vitest tests over the real route tree (25 new for M6).*
- ✅ **Playwright** — login → upload → review (fix the injected total) → approve → documents list → empty queue, against
  `docextract all` with the built SPA and the Fake provider (`scripts/e2e-server.sh`); CI job `e2e`, `make test-e2e`.
- ✅ **Docs** — `docs-site/dashboard.md` (review workflow, shortcuts, re-runs, uploads, export, settings), API guide
  (retention, `purged_at`, re-runs and saved corrections as seen by the API), CLAUDE.md layout/commands/conventions.
- ✅ **End to end** on `docker compose up` (dev stack, no provider key → Fake provider): demo seed → two curl uploads
  through `/v1` (`completed` with `"total":165.20` exact, `failed` `pdf_encrypted`, `purged_at` present) → the
  Playwright spec through Vite (login, dashboard upload, review, fix the injected total, approve, documents list,
  empty queue) → CSV and XLSX downloads (money verbatim in the CSV) → a dashboard re-run completing as run 2 with the
  activity trail → retention changed to 90 days; no server errors in the logs; doctor green at migration 0006 (only
  the dev-secrets and no-provider warnings). `make smoke` green.

Deferred / follow-ups: p50/p95 processing time on the overview (needs its own rollup — M9 with the analytics pages);
the credit ledger must key reservations per run (M8); a trigram index for document search if orgs grow large;
storage / BYO LLM keys / security settings pages (M10); an email to admins when a webhook endpoint is auto-disabled
(from M5).

### M7 Templates UI ✅ (branch `m7-templates-ui`, PR #13)

Decisions: D-035 (kickoff: google-re2 for regex rules, test-on-sample on an existing document charged like a re-run,
template `description` + auto-classify candidate list), D-036 (build notes).
Exit: a developer builds a custom template in the dashboard — field tree, rules, instructions, description — sees
problems and the portable schema live, tests the draft on one of the organization's documents, publishes immutable
versions, makes it the default or an auto-classify candidate, and extracts with it through `/v1`; the four built-ins
ship; regex rules cannot backtrack catastrophically.

- ✅ **Regex safety** — google-re2 (BSD-3-Clause): `regex` rules compiled with RE2 when a definition is parsed
  (backreferences / lookarounds / oversized patterns rejected) and evaluated with RE2 (`templates/patterns.py`).
  *Proof: `test_rules.py` (`^(a+)+$` on 1,000 characters returns at once; RE2-only syntax; every vector passes),
  `test_templates.py` (refused patterns), `check_licences.py` (82 direct deps), `test_supply_chain.py`.*
- ✅ **Template `description`** — optional, ≤ 300 characters, versioned (additive Appendix B.1 field), meta-schema
  regenerated; the classifier reads it, falling back to the instructions. *Proof: `test_templates.py` (meta-schema
  drift, limit), `test_pipeline.py` (descriptions in the classification prompt).*
- ✅ **Built-ins** — `credit_note`, `receipt`, `purchase_order` beside `invoice` (now v2 with its description).
  *Proof: `test_templates.py` (the four, portable compile), `test_schema_translate.py` (every built-in), three new seed
  cases scoring 100 % in `docextract eval --model fake:seed` (`test_eval.py`, 11 cases).*
- ✅ **Migration 0007** — one draft per template, draft `revision` / `updated_at` / `published_by`, `template_tests`
  (forced RLS), `llm_calls.template_test_id`, SECURITY DEFINER `purge_template_test_data()` (24 h; unfinished after
  2 h → failed). *Proof: `test_migrations.py` (models ↔ migrations), `test_rls.py`.*
- ✅ **Authoring API** `/api/internal/org/templates` — library (the org's templates incl. archived + built-ins, with
  default / auto-classify / replaces flags), create (blank / duplicate), detail, save draft (revision-checked → 409),
  discard, compile preview (problems with paths + portable schema), publish, version history, archive / restore;
  `templates:read` / `templates:manage`; audited. *Proof: `test_template_authoring.py` (10) — build → publish → `/v1`-style
  upload extracted with the version, new draft v2 while the document keeps v1, key rules, duplicate and replace a
  built-in (only once published), archive/restore, default protected, reviewers 403, cross-org 404 + RLS; CSRF test
  covers the new routes.*
- ✅ **Test on sample** — the editor's (unsaved) definition runs on one of the org's documents as a background job
  through the same engine; result only on the test run for 24 h; charged like a re-run, released on failure; no
  webhooks; LLM calls recorded against the test. *Proof: `test_template_tests.py` (9) — document, results, activity
  and webhooks untouched, usage +1 page, outage → `provider_unavailable` uncharged with every attempt recorded, claimed
  once, purge after 24 h / with the sample, abandoned runs failed, missing / deleted / encrypted samples, busy org
  re-deferred, internal error.*
- ✅ **Auto-classify** — processing setting `classify_templates` (null = every published template), validated; the
  classifier sees only those candidates. *Proof: `test_dashboard_api.py` (settings), `test_pipeline.py` (candidates).*
- ✅ **Fake provider** fits canned answers to the requested schema (custom templates in the demo and e2e).
  *Proof: `test_providers.py`, the pipeline/e2e runs with custom templates.*
- ✅ **Frontend** — Templates page (your templates + built-in gallery, create / duplicate dialog), builder (field tree
  with nesting, enum values and lists; one form per rule type with field pickers; settings with description,
  instructions and review policy; live problems next to the field or rule; portable-schema preview; test on sample
  with result checks and data; versions with "load into editor"; save / publish / discard / archive / make default;
  conflict reload; unsaved-changes guard), auto-classify candidates in processing settings, navigation.
  *Proof: 71 Vitest tests (17 new: `template-builder.test.ts`, `templates.test.tsx`, settings).*
- ✅ **Playwright** — `e2e/templates.spec.ts`: duplicate the invoice built-in → add a field → live problem → save →
  schema → test on a sample → publish → upload with the new template; CI job `e2e` runs both specs.
- ✅ **Docs** — `docs-site/templates.md` (built-ins, builder, field types, rules, RE2 syntax, drafts and versions,
  replacing a built-in, test on sample, automatic classification, limits); dashboard, API and LLM guides;
  `templates/README.md`; `eval/README.md`.
- ✅ **End to end** on `docker compose up` (rebuilt image, migration 0007, Fake provider): the Playwright templates spec
  through Vite against the dev stack; `/v1/templates` lists the four built-ins and the new `invoice_po`; a purchase
  order uploaded with `template=purchase_order` completes with `"total":2872.80` exact; doctor green at 0007.
  `make smoke` green (run as its own Compose project).

Deferred / follow-ups: per-plan template limits and the `auto_classify` entitlement (M8); the credit ledger must
reference test runs (`tst_…`) as well as extraction runs (M8, D-036); a real-provider test run of the new built-ins
(only the Fake provider was used — see the log); field-level correction rates per template version for the quality
page (M9).

## Phase 4 — Commercial & insight

### M8 Billing (`ee/`) ✅ (branch `m8-billing`, PR #14)

Decisions: D-018, D-037 (kickoff: BYO storage on Scale + Enterprise, Paddle checkout on its own page, annual billing
with monthly page grants, upgrades now / downgrades at renewal, the `fake` billing provider), D-038 (build notes).
Exit: with billing on, every organization has a plan whose entitlements are enforced (403 `feature_not_in_plan` /
`plan_limit_reached`), pages are reserved / committed / released per run in an append-only ledger that concurrent
uploads can't overdraw (402 `insufficient_credits`), subscriptions and top-ups bought through Paddle (or the fake
provider) are mirrored from provider events exactly once and reconciled daily, and owners manage it all on the
Billing page. Without billing nothing changes for self-hosters.

- ✅ **Migration 0008** — `plans` (app role read-only), `organizations.plan_id` → plans + `plan_overrides`,
  `subscriptions`, append-only `credit_ledger` (no UPDATE/DELETE for the app role), `org_credit_locks`, `billing_events`
  (unique provider event id); SECURITY DEFINER lookups (subscription / customer → org, org ids, open subscriptions,
  ledger violations, abandoned test runs); plan-capped `retention_due_extractions`. *Proof: `test_migrations.py`
  (models ↔ migrations), `test_rls.py`, `test_billing.py` (app role can't change plans or ledger rows).*
- ✅ **Plans + entitlements** — `billing/plans.yaml` (Free, Starter, Growth, Scale, Enterprise; monthly + annual prices,
  top-up packs, limits, features; Paddle price ids from `DOCEXTRACT_PADDLE_PRICE_*`) upserted by `docextract migrate`;
  typed `Entitlements` with operator overrides; `UNLIMITED` without billing. *Proof: `test_billing.py` (shipped plans,
  env prices, invalid files, idempotent sync + deactivation, override resolution).*
- ✅ **Enforcement** — custom templates (feature + count), webhooks (create / re-enable, `webhook_url`), automatic
  classification (`template=auto`, default, candidates, re-runs), members (invite + accept), retention cap (settings +
  purge), per-plan concurrency, priority queue (Scale), plan rate limits, one Free organization per owner, 10 sign-ups /
  IP / day. *Proof: `test_billing.py` (Free and Starter limits through the API, `/v1` 403s, override lifting a limit and
  setting a rate limit, concurrency 2, priority 10, retention due at 8 days on Free).*
- ✅ **Credit ledger** — lots (grants, top-ups, adjustments) with soonest-expiry-first reservations under a per-org row
  lock; commit / release per extraction run or template test run (D-034/D-036); monthly grants (Free on the signup
  anniversary, annual plans monthly), no rollover, 1-day renewal grace, 12-month top-ups; deleting a queued document and
  abandoned test runs release. *Proof: `test_billing.py` — grant/reserve/commit/release rows, 402 with details and
  nothing stored, **12 concurrent reservations against 5 pages → exactly 5 succeed**, re-runs / deletes / test runs keyed
  per run, month arithmetic, sweep grants and expiry, ledger check finds unsettled reservations and negative balances.*
- ✅ **Providers** — `BillingProvider` protocol; `FakeBilling` (local checkout / portal pages, signed tokens, refused in
  cloud); `PaddleBilling` in `ee/` (httpx client, transactions for checkout and top-ups, subscription PATCH with
  proration modes, cancel / resume, portal sessions, webhook signature verification and normalization, paginated
  listing, checkout page with its own CSP), registered by the ee plugin in cloud mode. *Proof: `ee/tests/test_paddle.py`
  (16: signature vector, bad signatures, rotation, normalization, every API call against `httpx.MockTransport`,
  errors, registration), `test_billing_paddle_app.py` (cloud app: signed webhook applied once, forged refused, checkout
  page, doctor wants prices; skipped in the community build).*
- ✅ **Subscription mirror + events** — snapshots → `subscriptions` + org plan; upgrades at once with a prorated extra
  grant (once per period and plan), downgrades scheduled for the renewal, cancellation at period end, canceled / paused →
  Free; top-ups → lots; webhook endpoint `/billing/webhooks/<provider>`; `billing_events` exactly-once (concurrent
  duplicates lose on the unique index); stale snapshots ignored; daily reconciliation. *Proof: `test_billing.py`
  (checkout → Starter, upgrade at 15 days → +half of 4,000 pages, no double grant, downgrade at renewal, annual monthly
  pages, cancel / resume / canceled → Free, **4 concurrent deliveries of one event → processed once**, unmatched and
  unknown prices, stale snapshot).*
- ✅ **Scheduled work + doctor** — hourly credit sweep, nightly ledger invariant check (log + metric), daily
  reconciliation; doctor `billing` check (plans synced, self-serve plans priced, provider ping; `fake` warns).
  *Proof: `test_billing.py`, `test_billing_paddle_app.py`.*
- ✅ **Billing UI + 402 handling** — Billing page (plan and renewal, credits with lots and period usage, plans with
  monthly / annual prices, upgrade / downgrade / cancel / keep, top-up, portal, credit history), Billing in the navigation
  only with billing and `billing:read`, upgrade links on 402 / 403 plan errors (upload, re-run, template test, template
  create, webhooks, invitations, settings), plan-gated buttons greyed out with a notice. *Proof: 7 new Vitest tests
  (`billing.test.tsx`; 78 in all), Playwright `e2e/billing.spec.ts` on a second server with the fake provider.*
- ✅ **Docs** — `docs-site/billing.md` (plans, enforcement, ledger, plan changes, Paddle setup with the signature
  vector, the fake provider), API and dashboard guides, `.env.example`, Compose, CLAUDE.md (layout, conventions,
  D-037/D-038).
- ✅ **BYO-storage plan decided** (D-021 → D-037: Scale and Enterprise).
- ✅ **End to end** on `docker compose up` with `DOCEXTRACT_BILLING_PROVIDER=fake` (OpenAI key blanked, Fake LLM):
  migration 0008 + plans synced, doctor green (dev secrets, no provider and fake billing warn), the Playwright billing
  flow through Vite (Free limits → Starter checkout → top-up → Growth upgrade → upload charged), `/v1/usage` with the
  credit period and balance, an `auto` upload accepted on Growth.

Deferred / follow-ups: disposable-email blocking for Free sign-ups (needs a maintained domain list with a compatible
licence; M11); operator credit adjustments and plan overrides UI (M9 tools; the ledger's `adjust` and
`plan_overrides` exist); BYO-LLM add-on pricing (M10 with BYO keys); a balance snapshot if ledgers grow large (lots
are summed on every reservation); no real Paddle sandbox run (no account) — the adapter follows Paddle Billing's
documented API and is verified against mocked HTTP.

### M9 Dashboards ✅ (branch `m9-dashboards`, PR #15, stacked on `m8-billing`)

Decisions: D-039 (kickoff: operator actions audited in the organization's own log and the operator log), D-040
(build notes).
Exit: customers see their quality (correction rates), usage (by day, API key, template, source; CSV) and
processing-time percentiles from rollups; platform operators see the business (MRR, churn, conversion, margins)
and operations (queue, failures, breakers, LLM calls, spend, webhooks) across organizations, and act — read-only
impersonation, credit adjustments, plan overrides, re-queue, kill-switch — with every action audited.

- ✅ **Migration 0009** — `usage_breakdown_daily` and `processing_times_daily` (tenant RLS, backfilled from finished
  extractions), `provider_health.forced_open` (+ reason, time), `sessions.impersonated_org_id` (+ expiry), indexes for
  cross-tenant windows, SECURITY DEFINER `rollup_gaps`. *Proof: `test_migrations.py` (models ↔ migrations),
  `test_rls.py`.*
- ✅ **Rollups** — the pipeline and template tests write the breakdown (API key / template / source) and the
  processing-time histogram in their persist transaction; an hourly task fills days without rollups from the
  extractions, never changing existing rows. *Proof: `test_analytics.py` (dashboard + API runs broken down and timed,
  bucket bounds equal the migration's and Postgres `width_bucket`, backfill of a missing day and no change to existing
  rows).*
- ✅ **Customer analytics** — overview p50 / p95 processing time; `/org/quality` (per template and field, worst fields
  with ≥ 5 extractions, zero-filled trend); `/org/usage` (+ CSV with the formula-injection guard); `analytics:read`.
  *Proof: `test_analytics.py` (6).*
- ✅ **Operator console API** — `/api/internal/admin` for platform admins only (404 otherwise): business (MRR with
  annual ÷ 12 and operator prices, churn, Free → paid, top organizations, margins flagged above 50 %), operations
  (queue with oldest wait, jobs/min, failures, breakers, LLM calls per model with p50/p95, fallback rate, spend spike,
  webhooks), organization search and detail. *Proof: `test_admin.py` (MRR exact to the cent, margin flags, LLM
  percentiles, failure counts).*
- ✅ **Operator tools** — read-only impersonation for an hour (every unsafe method refused `403 read_only`, banner,
  stop), credit adjustments (ledger `adjust`), plan + override changes (validated), re-queue of failed documents (one
  organization, or every organization by failure code), the provider kill-switch (`forced_open`, honoured by every
  breaker within 5 s); all audited in the organization's log and listed in the operator log. *Proof: `test_admin.py`
  (impersonation scope, expiry and audit trail; adjustments and overrides reflected in billing and entitlements;
  re-queue as run 2; kill-switch on fresh breaker boards; operator log pagination).*
- ✅ **Frontend** — Quality and Usage pages (Recharts, CSV download), processing time on the overview, the operator
  console (Business, Operations with the kill-switch and global re-queue, Organizations with detail and tools, Operator
  log), the impersonation banner; platform admins without an organization land on the console. *Proof: 84 Vitest tests
  (6 new in `insights.test.tsx`), Playwright `e2e/operator.spec.ts` (usage → quality → console → impersonate → stop →
  operator log).*
- ✅ **Docs** — `docs-site/operator.md`, the dashboard guide (Quality, Usage, processing time), roles, CLAUDE.md
  (layout, conventions, D-039/D-040); coverage gate now includes `analytics` (99.2 %) and `admin` (94.9 %).
- ✅ **End to end** on `docker compose up` (fake billing, Fake LLM): migration 0009, doctor green at 0009, an operator
  created with `create-admin`, the Playwright operator flow through Vite against the dev data (billing figures: MRR from
  the demo organization's Growth subscription).

Deferred / follow-ups: per-plan priority beyond Procrastinate's job priority; customer-facing LLM cost (kept for
operators); alerting on the spend spike and ledger violations beyond metrics and logs (an alert channel arrives with
the runbooks, M11); a trigram index / materialized views if the cross-tenant windows grow large.

## Phase 5 — Distribution & launch

### M10 Self-host packaging & EE ✅ (branch `m10-selfhost-ee`, PR #16)

Decisions: D-041 (kickoff: signxml-based SAML SP, verified domains for SAML/SCIM, licence warn-then-grace,
audit-log export + custom roles + the BYO-LLM add-on in scope), D-042 (build notes).
Exit: a self-hoster runs DocExtract behind Caddy (Compose) or on Kubernetes (Helm, KEDA-scaled workers) with a
Grafana dashboard and written install / upgrade guides; organizations bring their own storage bucket and LLM keys;
an Enterprise licence (verified offline) or the Cloud's Enterprise plan unlocks SAML SSO, SCIM provisioning,
audit-log export and custom roles from `ee/`; the community build (ee/ deleted) still passes.

- ✅ **Edition + licence** — `docextract.edition` (community / enterprise / cloud; which ee features are on),
  Ed25519-signed licence keys (`dxl1.` payload + signature, key id) verified offline in `ee/licensing`; seats (users
  with a membership) and expiry warn, 14-day grace after expiry, then ee features off (core untouched);
  `python -m docextract_ee.licensing keygen|issue|inspect`; doctor check, startup warnings, operator console card,
  `edition` + `ee_features` in `/api/internal/meta`. *Proof: `test_edition.py`, `ee/tests/test_licensing.py` (round
  trip, unknown key, tampered payload, a foreign signature under a trusted key id, malformed keys, grace, tool),
  `test_ee_licence.py` (console card, doctor states).*
- ✅ **`ee/` Alembic branch** (D-018) — plugins contribute version locations and models; `docextract migrate` upgrades
  core then every head under an advisory lock and keeps a removed plugin's rows aside; doctor compares every head;
  `migrate --check`. *Proof: `test_migrations.py` (one head per branch, at head, removed-plugin upgrade, models ↔
  schema with ee), `test_rls.py` (ee tables included), `test_cli.py::test_migrate_check`, community job.*
- ✅ **Migration 0010** (core) + **ee_0001** — `storage_configs`, `llm_credentials`, `custom_roles`, role `custom` on
  memberships / invitations, `extractions.storage_config_id`, `llm_calls.byo`, `usage_daily.byo_llm_cost_usd`,
  `subscriptions.addons`; ee: `org_domains`, `sso_settings`, `saml_assertions`, `scim_tokens|users|groups|group_members`
  with forced RLS and narrow lookups. *Proof: `test_migrations.py`, `test_rls.py`.*
- ✅ **Custom roles** — resolved in core for every permission check (survive a lapsed licence), granted only by those
  holding every permission involved, never owner-only permissions; CRUD in `ee/` behind `custom_roles`; members and
  invitations pick them. *Proof: `test_custom_roles.py` (core resolution, feature gate, CRUD, edits apply at once,
  role in use 409, nobody grants more than they hold).*
- ✅ **2FA enforcement** — `require_two_factor`: members without TOTP get `403 two_factor_required` except reading
  the organization and leaving; turning it on needs your own 2FA. *Proof: `test_org_security.py`; Vitest gate page.*
- ✅ **BYO storage** (§8.3, `byo_storage`) — Settings → Storage with a probe, encrypted options, documents read where
  written, `/files/byo` links, option allow-list + SSRF guard, cloud rules, retention skipping a broken bucket.
  *Proof: `test_byo_storage.py` (SeaweedFS as the customer's bucket: upload → pipeline → links → rotation → switch
  back → delete → retention; validation rules; plan gate); dev stack through the UI (page image from the bucket).*
- ✅ **BYO LLM keys** (§10.3, `byo_llm`) — Settings → LLM keys (tested before saving), `Router.for_org`, keys only,
  BYO calls outside the shared breakers, `byo` cost apart and out of operator margins and the spend metric.
  *Proof: `test_byo_llm.py` (route composition, breakers untouched, kill-switch honoured, API, plan, pipeline on the
  organization's key, keys-only failure).*
- ✅ **BYO-LLM add-on** (§14.2, D-038) — 40 % off through a provider discount; gives `byo_llm`, forces keys only;
  fake + Paddle (subscription discount, discounted top-ups, webhooks); MRR net of it. *Proof: `test_billing_addon.py`,
  `ee/tests/test_paddle.py::test_the_byo_llm_addon_is_a_subscription_discount`.*
- ✅ **Verified domains** (ee) — DNS TXT (dnspython) or a platform admin's manual verification; one organization per
  verified domain. *Proof: `test_ee_domains.py`.*
- ✅ **SAML SSO** (ee, `sso`) — metadata import, SP metadata, SP-initiated login with discovery by email domain, ACS
  verified with signxml (signed element only), JIT accounts on verified domains, linking, enforcement with
  break-glass owners. *Proof: `test_ee_saml.py` (18: wrapping, tampering, foreign key, conditions, replay, foreign
  domain, cookie-less, linking, enforcement); Playwright `e2e/sso.spec.ts` against a test IdP on another origin.*
- ✅ **SCIM 2.0** (ee, `scim`) — tokens, discovery resources, Users and Groups (Okta and Entra shapes), group → role
  mapping, owners left alone. *Proof: `test_ee_scim.py`.*
- ✅ **Audit-log export** (ee, `audit_export`) — CSV / JSON Lines for a date range, streamed. *Proof:
  `test_ee_audit_export.py`.*
- ✅ **Frontend** — Settings → Roles, Security (2FA, domains, SAML, SCIM), Storage, LLM keys; custom roles in pickers;
  audit export; the add-on on Billing; "Sign in with SSO" and SAML errors on the login page; the 2FA gate; licence
  card and domain tool in the operator console. *Proof: 91 Vitest tests (7 new in `enterprise.test.tsx`); 5 Playwright
  specs.*
- ✅ **Compose profiles** — `caddy` (automatic HTTPS for `DOCEXTRACT_DOMAIN`). *Proof: `scripts/smoke-caddy.sh` (TLS,
  readyz, SPA, HSTS/CSP, HTTP → HTTPS), CI job `caddy`.*
- ✅ **Helm chart** — api / worker / scheduler, migrations in the API init container, Service, Ingress, HPA, KEDA
  ScaledObject, PDB, PodMonitor, existing secrets, llm.yaml ConfigMap. *Proof: `helm lint`, kubeconform (Kubernetes +
  CRD schemas), `scripts/smoke-helm.sh` on kind (install, rollouts, readyz, doctor, upgrade) — CI job `helm`.*
- ✅ **Grafana dashboard** — `deploy/grafana/docextract.json` (27 panels). *Proof:
  `test_observability.py::test_the_grafana_dashboard_queries_only_metrics_that_exist`.*
- ✅ **Docs** — `docs-site/self-hosting.md`, `upgrading.md`, `licensing.md`, `sso.md`, `scim.md`; storage, LLM, roles,
  billing, operator, dashboard and authentication guides updated; `SECURITY.md`, `CONTRIBUTING.md`, `CHANGELOG.md`;
  `CLA.md`, `TRADEMARK.md` (placeholders marked for legal review).
- ✅ **Definition of done** — backend 1044 tests (community build 955 + 9 skipped), coverage 91 % (storage, orgs and
  ee/ now in the per-package gate); frontend 91 Vitest + 5 Playwright; ruff, mypy, ESLint, tsc clean; public API
  unchanged; `make smoke`, the Caddy and Helm smoke tests green; dev stack end to end.

### M11 Hardening & Cloud ✅ (branch `m11-hardening-cloud`, PR #17)

Decisions: D-043 (kickoff: AWS KMS wraps data keys in core, RLS admin-role policies instead of BYPASSRLS, Terraform
validated offline, WAF on CloudFront), D-044 (build notes).
Exit: the §17 checklist is walked with every finding fixed or recorded; 100 concurrent uploads and a primary-provider
outage pass without losing a document; a backup restores into a working instance by script; the Cloud runs on AWS from
Terraform with KMS-wrapped secrets on a database role without BYPASSRLS; a tag publishes signed multi-arch images with
SBOMs and the Helm chart; runbooks and alerts cover the §18 failure modes.

- ✅ **RLS without BYPASSRLS** (D-020, D-043) — migration 0011: a policy `TO <admin role> USING (true)` on every RLS
  table, the helpers add it to new tables; the admin role is created without BYPASSRLS (Compose, CI, docs); doctor
  `rls.admin_role`, and an app role inside a table-owning role is refused. *Proof: the whole suite runs with a
  NOBYPASSRLS admin role; `test_rls.py` (the admin role through its policies only, only it is named);
  `test_doctor.py` (membership, a table without the policy).*
- ✅ **Managed PostgreSQL bootstrap + database TLS** — `docextract bootstrap-db` as a non-superuser master user,
  idempotent, resets passwords from the URLs; libpq TLS parameters (`sslmode=verify-full`, `sslrootcert`, inline
  `DOCEXTRACT_DATABASE_CA_CERT_PEM`) for both drivers (finding F1). *Proof: `test_bootstrap_db.py` as an RDS-like
  `CREATEROLE CREATEDB` master, then migrate + doctor; `test_db_tls.py` against a TLS-only PostgreSQL (verify-full with
  a file and inline, a foreign CA refused, no-TLS turned away, the worker's queue pool over verified TLS).*
- ✅ **AWS KMS envelope keys** (D-021 closed) — `DOCEXTRACT_KMS_KEY_ARN`: KMS generates and wraps data keys (botocore),
  five-minute cache; `rotate-keys` moves master-key values onto KMS and rewraps between KMS keys (`ReEncrypt`); doctor
  round trip. *Proof: `test_kms.py` (fake KMS with real AES and context binding, cache, tampering, outages, every
  rotation path through the database, doctor, botocore Stubber request shapes and error mapping).*
- ✅ **§17 security review** — `docs-site/ops/security-review.md`: every item with evidence; findings fixed: database
  TLS (F1), BYPASSRLS (F2), organizations' LLM gateways re-checked at every connection (F3, `test_llm_egress.py`),
  outbound URLs out of logs (F4), signed-link paths out of logs (F5), no `server` banner (F6), image base refresh (F7),
  disposable emails (F8); F9–F10 accepted, F11 (legal placeholders) open; `docs-site/subprocessors.md`; Trivy
  (secrets, IaC, image) in CI. *Proof: the review; CI `supply-chain` and `docker` steps.*
- ✅ **Disposable-email blocking** (deferred from M8) — CC0 list (9,199 domains, pinned commit) refused at sign-up with
  billing on. *Proof: `test_auth.py` (three domains incl. a subdomain, allowed without billing).*
- ✅ **Status endpoint** (§18) — `GET /api/internal/status` (public, cached 10 s) and the `/status` page. *Proof:
  `test_status.py` (breaker combinations, kill-switch, probe due, cache, Fake provider); 2 Vitest tests.*
- ✅ **Alerts** — 13 Prometheus rules (`deploy/prometheus/alerts.yml`, Helm `PrometheusRule`) linked to runbooks;
  CloudWatch alarms in Terraform. *Proof: promtool unit tests (CI `helm`); `test_ops_docs.py` (metrics exist, runbook
  anchors resolve, chart copy identical, Terraform alarm links); kubeconform on the rendered PrometheusRule.*
- ✅ **Load test + outage simulation** — `scripts/load-test.sh`: api + 2 workers + scheduler, two mock providers, the
  primary fails after a quarter. *Proof: 100/100 accepted (p95 893 ms), all finished in 16.3 s, 75 on the fallback,
  breaker opened and closed after recovery; CI job `load`; `docs-site/ops/load-testing.md`.*
- ✅ **Backup / restore drill** — `scripts/backup-restore-drill.sh`: seed, `pg_dump --enable-row-security` as the admin
  role, restore into a scratch database and directory, serve, verify. *Proof: 15 checks green (row counts, doctor's
  database / migration / RLS / encryption / storage, isolation, secrets decrypt, files present, API reads back); CI job
  `backup-drill`; `docs-site/ops/backup-restore.md` (incl. RDS point-in-time restore).*
- ✅ **Runbooks** (`docs-site/ops/`) — index, alerts, provider outage, queue backlog / silent scheduler, database
  failover / load / storage, storage outage, credential rotation, backup and restore, releasing, load testing.
  *Proof: `test_ops_docs.py` (every alert links to an existing section; relative links resolve).*
- ✅ **Terraform for AWS** (§3.3) — module + `examples/production`: VPC (flow logs), ECS Fargate ARM64 (api with
  migrations in an init container, worker scaled on `WorkerJobs` per task, scheduler, one-off jobs task for
  `bootstrap-db` / doctor), ALB (CloudFront only + secret header), CloudFront + WAF, RDS PostgreSQL 16 (verify-full, PITR,
  managed master secret), S3 SSE-KMS (versioned, access logs), Valkey (TLS + auth), Secrets Manager, KMS (data, envelope),
  SES (DKIM, MAIL FROM), CloudWatch alarms → SNS; the scheduler's EMF queue metric. *Proof: `terraform fmt`,
  `validate`, `terraform test` (7 runs with mocked providers), tflint (AWS ruleset), Trivy IaC clean — CI job
  `terraform`. Not applied to a real account (D-043).*
- ✅ **Release pipeline** — `release.yml`: full + community images, linux/amd64 + arm64, pushed by digest, Trivy gate,
  cosign keyless signatures, SPDX SBOM attestations + BuildKit SBOM/provenance, then tags; the chart pushed to GHCR as
  OCI and signed; the release drafted from the changelog, published last; `scripts/release_version.py`. *Proof:
  actionlint; PR job builds the SBOM; local rehearsal against a registry (multi-arch community build, both platforms
  run, `ee` stripped, Trivy per platform, sign/attest/verify, tag after signing, unsigned digest refused, chart push /
  sign / verify / template from OCI); `docs-site/ops/releasing.md`.*
- ✅ **Nightly eval** (deferred from M4, §16) — `nightly-eval.yml`: cheap models on `eval/benchmark/`, skipped without
  key secrets, issue on regression. *Proof: the eval step run locally with `fake:seed`; actionlint.*
- ✅ **Definition of done** — see the log entry below.
---

## After the roadmap

### Public front page ✅ (branch `feat/landing-page`, D-045)

- ✅ **Landing page at `/`** for signed-out visitors (signed-in users still go to their organization): the problem,
  one invoice followed through arrive → read → check → review → deliver (sticky, scroll-driven), a playground running
  the built-in invoice template's four checks on exact decimals in the browser, who it is for (six teams), choosing
  template fields, provider fallback, cloud vs own servers, sign-up / sign-in calls to action. App theme and fonts,
  plain language. *Proof: `src/test/landing.test.tsx` (checks logic, page, playground, template fields, use cases);
  `e2e/landing.spec.ts`; checked in the browser in light, dark and at phone width.*
- ✅ **Sign-up flow** — "Account · Confirm email · Organization" steps on register, confirm-email and onboarding;
  the brand mark on the signed-out pages. *Proof: `landing.test.tsx` (steps advance after registering),
  `auth-pages.test.tsx`.*

---

## Maintenance

- 2026-11-30 — Refreshed vulnerable Python and frontend packages and pinned a current
  Python 3.12 Bookworm base image with current security fixes for PAM, Zstandard and zlib.
  The existing CI audit and image scan verify the refresh.
- 2026-11-30 — Stabilized the Paddle webhook test against billing-period expiry and let review
  tests wait for the destination screens. The backend and frontend CI jobs verify both tests.
- 2026-11-30 — Added the 53-second captioned DocExtract teaser to the README as a GitHub video
  attachment (PR #48). Checked that the MP4 decodes with video and audio.
- 2026-11-30 — Consolidated pending container and workflow action pin updates. Dependabot now
  groups Docker and Compose image updates together and groups minor and patch Actions updates.
  The registry manifests, CI jobs and Compose checks verify the new pins.
- 2026-11-30 — Reviewed pending dependency updates. Updated SQLAlchemy within the 2.1 line and
  resolved the requested Python tools and libraries without upgrading unrelated packages. The queue
  version matches its vendored SQL schema. CI tests the same SeaweedFS and Valkey pins as Compose.

## Log

- 2026-09-28 — Kickoff review of ARCHITECTURE.md; all proposals accepted (D-001…D-020, open items
  in D-021). M1 started on branch `m1-foundation`.
- 2026-09-28 — M1 backend done: settings, app factory, error envelope, Decimal JSON, UUIDv7/public
  IDs, DB + RLS + Alembic baseline, Procrastinate queue (transactional enqueue verified with a real
  worker), CLI roles, doctor, SPA serving, ee plugin boundary. 100 tests pass (1 Tesseract test
  skipped locally, runs in CI). Verified `docextract all` end to end: HTTP, embedded worker,
  periodic heartbeat, graceful SIGTERM shutdown. Findings: FastAPI 0.141 nests included routers
  (spec export uses `iter_route_contexts`); Procrastinate `with_connector` breaks periodic tasks
  (queue opens the one app on its own psycopg pool instead).
- 2026-09-28 — M1 frontend + packaging done: React shell (TanStack Router/Query, Tailwind v4,
  shadcn/ui, generated openapi-fetch client; 7 Vitest tests), OpenAPI snapshots, Docker image
  (UID 10001, read-only root FS, Tesseract; `scripts/smoke-image.sh` green: migrate, doctor all
  checks OK, `all` serves API + SPA), dev stack via `docker compose up` (API, Vite proxy, Mailpit,
  hot reload verified), Makefile, community build (ee/ deleted → 98 core tests pass), supply-chain
  audit clean. `make test-docker`: 101 passed, nothing skipped. CI workflow written (SHA-pinned);
  awaiting the first run on the M1 PR.
- 2026-09-28 — M1 complete. PR #1 CI green on first run: backend 101 passed (Tesseract test ran),
  community (ee/ deleted) 99 passed, frontend, supply chain, Docker image smoke, and
  `docker compose up` smoke. Next: M2 Identity & orgs (start by proposing the role→permission
  matrix, D-013).
- 2026-09-28 — M2 backend (two power cuts, nothing lost — work is pushed after every slice): envelope
  encryption, signed tokens, Postgres rate limiter; migration 0002 (identity tables, RLS on
  `app.org_id` / `app.user_id`, id-only SECURITY DEFINER lookups); email queue + backends; accounts,
  sessions, CSRF, TOTP; orgs, members, invitations, API keys, audit log. 247 backend tests pass.
  Fixed an M1 latent bug: Procrastinate kept a closed external pool, so reopening the queue in one
  process failed. Next: OIDC, CLI (`create-admin`, `rotate-keys`), doctor, frontend.
- 2026-09-28 — M2 complete. OIDC (mock-provider tests), `create-admin` / `--demo`, `rotate-keys`,
  doctor encryption + email checks, frontend auth/onboarding/org/account pages (27 Vitest tests).
  Backend 282 passed (coverage 88 %, auth 92.4 % — coverage now traces greenlets), community 280,
  audit clean. End-to-end on `docker compose up` via Mailpit. PR #2 (stacked on #1) CI green.
  Merging was blocked by the session's permission policy; the maintainer merges #1 then #2.
  Next: M3 Storage & ingest.
- 2026-09-29 — New workstation set up (uv 0.12 + Tesseract 5.5 via Homebrew, `make setup`); baseline on
  merged master: 283 backend + 27 frontend tests pass, nothing skipped. M3 started on `m3-storage-ingest`;
  kickoff questions answered (D-026).
- 2026-09-29 — M3 complete on `m3-storage-ingest`: BlobStore (local + obstore S3/GCS/Azure, SeaweedFS in tests/CI/Compose),
  template definition + compiler + rules engine + invoice built-in, migration 0003, streaming upload with sniffing /
  page count / idempotency / test-key cap / transactional enqueue, the full `/v1` read + action surface, per-org rate
  limits (Postgres + Valkey), Scalar `/docs`, oasdiff CI gate. Backend 530 passed (community 528), frontend 27; coverage
  91 % (templates 97.5, billing 98.4, auth 92.5); audit clean; `make smoke` green; end to end on the dev stack with S3.
  Found and fixed along the way: multipart part headers overwritten when one chunk held several parts; an expired
  idempotency key blocked reuse until purged; `strip-ee.sh` was GNU-sed only. PR #8. Dependabot's five
  major-upgrade PRs (#3–#7: Python 3.14, Node 26, PostgreSQL 18, TypeScript 7) conflicted with D-022/D-023 and were
  closed; `dependabot.yml` now ignores those majors. Next: M4 Pipeline & LLM router.
- 2026-09-29 — M4 started on branch `m4-pipeline-llm-router`. Kickoff (D-028): Anthropic's strict output caps
  union-typed parameters at 16 (the invoice has 21 nullable fields) → strict only when the schema fits, else a
  forced tool validated by the router; prometheus-client `/metrics` on its own port + OpenTelemetry traces over
  OTLP; self-host without a provider key routes to the Fake provider. Model IDs and prices looked up in the
  providers' docs (D-029): GPT-6 luna/sol, Claude Haiku 4.5 / Sonnet 5.5, Gemini 3.5 Flash-Lite / 3.8 Flash.
- 2026-09-29 — M4 done: LLM layer (config, pricing, schema translation, five adapters, router, breakers), pipeline
  (preprocess, prompts, DB-free engine, worker with slots / backoff / retries / recovery, persist, orphan sweep),
  migration 0004, page-image redirect, doctor LLM check, metrics + traces, `docextract eval` with eight synthetic seed
  cases. 678 backend tests pass (community build 676), coverage 91 %, frontend 27; audit clean; oasdiff additive;
  dev stack end to end on the Fake provider; runtime image read-only green; `make smoke` green.
- 2026-09-30 — Evaluation data (D-030): `eval/benchmark/` — the shared model benchmark, committed: 16 fictional
  cases built on Codex's `codex/eval-dataset` work (born-digital PDFs incl. multi-page, comma decimals, credit note,
  injection, missing fields, total mismatch, due-before-issue; handwriting ground truth + rotated, low-light, blur,
  low-resolution, heavy-compression and HEIC copies; one AI-generated handwritten photo). Labels corrected before
  committing (values the documents didn't print, a total off the page, an all-null photo label).
  `scripts/verify_eval_dataset.py` (origin, licence, sha256, rules agreement) runs in the test suite; the 50 SROIE
  receipts stay local (`scripts/fetch_eval_receipts.sh`).
- 2026-09-30 — M5 started on branch `m5-webhooks`. Kickoff (D-031): private-network opt-in for self-hosted LAN
  receivers, per-request `webhook_url` replaces the default endpoint, auto-disable after 50 failed deliveries, 24 h
  rotation overlap.
- 2026-09-30 — M5 done: migration 0005, signing (+ Node reference test), SSRF guard with IP pinning, delivery task with
  the retry schedule and auto-disable, pipeline/approval events, internal management API, delivery log + resend + test
  event, 30-day purge, docs. 796 backend tests pass (community build 794), coverage 92 % (webhooks 96.8 %, now in the
  per-package gate), frontend 29; dev stack end to end (host receiver, signature verified); `make smoke` green.
  Phase 2 (headless product) complete. Next: M6 Dashboard core.
- 2026-09-30 — M6 started on branch `m6-dashboard-core`. Kickoff (D-033): XlsxWriter for XLSX exports, re-runs in place
  as new runs of the same extraction, re-run route = LLM route (`extract` / `escalate`), retention 30 days by default
  with "keep forever" on self-host.
- 2026-10-01 — M6 done: migration 0006 (runs, search, retention), shared review actions, the internal documents /
  validate / export / overview / settings / templates APIs, the hourly retention purge, and the dashboard (overview,
  documents, review screen, review queue, upload, API keys, webhooks, settings) with Playwright login → approve in CI.
  Backend 822 tests (community build 820), coverage 92 % (extractions 96.2 %, now in the per-package gate); frontend 54
  Vitest + 1 Playwright; audit clean; oasdiff additive (`purged_at`); `make smoke` green; end to end on the dev stack.
  Found along the way: JSONB reorders object keys (exports and the review form rebuild definition order); an
  `<img>` can't send the org header (signed `/files` links instead of redirects); Node's fetch can't read jsdom's
  File/FormData, and Node 24's can't parse multipart under jsdom at all (upload tests record FormData fields instead); fieldsets default to `min-width: min-content`.
  Next: M7 Templates UI.
- 2026-10-01 — M7 started on branch `m7-templates-ui`. Kickoff (D-035): google-re2 for template regex rules, test on
  sample = the editor's draft on an existing document, charged like a re-run, template `description` +
  `classify_templates` for automatic classification.
- 2026-10-01 — M7 done: RE2 regex rules, the credit note / receipt / purchase order built-ins with descriptions,
  migration 0007, the builder API (drafts with revisions, compile preview, publish, versions, archive), test runs as
  background jobs, auto-classify candidates, the templates library and builder in the dashboard, Playwright builder
  flow. Backend 872 tests (community build 870), coverage 92 % (templates 97.1 %); frontend 71 Vitest + 2 Playwright;
  audit clean; oasdiff: no public change; `make smoke` green. The dev stack now has a real OpenAI key in the root
  `.env`; the end-to-end run overrode it to stay on the Fake provider, so no paid calls were made. Found along the way:
  an org draft with a built-in's key hid the built-in until published (resolution now needs a published version);
  `required_if.if_equals` changed meaning after a round trip as a decimal string; `make smoke`'s `down -v` targeted the
  dev stack's own volumes (now a separate Compose project). Phase 3 (product UI) complete. Next: M8 Billing.
- 2026-10-02 — M8 started on branch `m8-billing` (the user asked to finish phase 4: M8 and M9 as two branches /
  PRs). Kickoff (D-037): BYO storage on Scale + Enterprise, Paddle checkout on its own page, annual billing with
  monthly page grants, upgrades now / downgrades at renewal, a `fake` billing provider for development and E2E.
- 2026-10-02 — M8 done: migration 0008, plans + entitlements + enforcement, the credit ledger keyed per run, the
  subscription mirror with exactly-once provider events and reconciliation, Paddle in `ee/`, the fake provider, the
  Billing page and plan-aware UI. Backend 929 tests (community build 905 + 1 skipped), frontend 78 Vitest + 3
  Playwright; ruff, mypy, ESLint, tsc clean; public API unchanged; dev stack end to end on the fake provider.
- 2026-10-02 — M8: PR #14, CI green. M9 started on branch `m9-dashboards` (stacked on `m8-billing`). Kickoff (D-039):
  operator actions on an organization are audited in its own audit log as well as the operator log.
- 2026-10-02 — M9 done: migration 0009, breakdown and processing-time rollups with the hourly backfill, Quality and Usage
  pages, processing-time percentiles, the operator console (business, operations, organizations, tools, operator log)
  with read-only impersonation and the kill-switch. Backend 945 tests (community build 925 + 1 skipped), coverage 92 %
  (analytics and admin now gated); frontend 84 Vitest + 4 Playwright; dev stack end to end. Phase 4 (commercial &
  insight) complete. Next: M10 Self-host packaging & EE.
- 2026-10-02 — M10 started on branch `m10-selfhost-ee` (the user asked to start phase 5). Kickoff (D-041): SAML on
  signxml with our own narrow SP, SAML/SCIM limited to verified domains (DNS TXT), licence seats/expiry warn then a
  14-day grace, and audit-log export, custom roles and the BYO-LLM add-on all in M10.
- 2026-10-02 — M10 done: editions and offline Enterprise licences, the `ee/` Alembic branch, migration 0010, custom
  roles, required 2FA, organizations' own storage buckets and LLM keys, the BYO-LLM add-on, verified domains, SAML SSO
  (signxml, browser-tested against a test IdP), SCIM 2.0, audit-log export; the Caddy profile, the Helm chart (installed
  on kind), the Grafana dashboard, self-hosting / upgrade / licensing / SSO / SCIM guides, SECURITY, CONTRIBUTING,
  CHANGELOG and the CLA / trademark placeholders. Backend 1044 tests (community 955 + 9 skipped), coverage 91 %;
  frontend 91 Vitest + 5 Playwright. Found along the way: Alembic folds a `depends_on` target out of `alembic_version`
  (plugin branches are independent now), a Helm post-install migration hook deadlocks `--wait` (the API pods migrate in
  an init container), the users table's RLS hides deactivated SCIM users from the organization (SCIM keeps its own
  copy), Caddy refuses an empty `email`. The production licence-signing key was generated on the maintainer's
  workstation (`~/.config/docextract/licence-signing/`); only its public half is in the repo. Next: M11 Hardening &
  Cloud.
- 2026-10-02 — M10: PR #16 merged. M11 started on branch `m11-hardening-cloud`. Kickoff (D-043): AWS KMS wraps data keys
  (core, botocore), RLS admin-role policies so no database role needs BYPASSRLS (the RDS master user can't grant it),
  Terraform validated offline (no AWS account), CloudFront in front with the WAF on CloudFront.
- 2026-10-03 — M11 done: RLS without BYPASSRLS (migration 0011, admin-role policies), `docextract bootstrap-db`, database
  TLS for both drivers, AWS KMS envelope keys, the §17 review (8 findings fixed: database TLS, BYPASSRLS, organizations'
  LLM gateways re-checked per connection, outbound URLs and signed links out of logs, server banner, stale image layer,
  disposable emails), the public status page, 13 Prometheus alerts with runbooks, CloudWatch EMF queue depth, the load
  test with a provider outage, the backup / restore drill, runbooks and the security review in `docs-site/ops/`,
  Terraform for the Cloud on AWS (validated offline, D-043), the release pipeline (signed multi-arch images with SBOMs,
  the chart on GHCR) and the nightly eval. Backend 1098 tests (community 1009 + 9 skipped), coverage 91 % (every
  package gate met); frontend 93 Vitest + 5 Playwright; ruff, mypy, ESLint, tsc, actionlint, tflint, Trivy (secrets,
  IaC, image) clean; pip-audit and npm audit clean; OpenAPI public spec unchanged (internal: `getStatus`); `terraform
  test` 7/7; promtool tests; `make smoke`, the image smoke (migrate, doctor all green with a NOBYPASSRLS admin role),
  load test and backup drill green; the release mechanics rehearsed against a local registry; dev stack migrated to
  0011. Found along the way: no database URL gave TLS to both drivers (asyncpg vs psycopg parameters); PostgreSQL 16's
  CREATEROLE creators can't SET ROLE to roles they create until they grant it; mock providers can't fill nested blocks
  (DKIM tokens read through the data source); Trivy can't parse a multi-member uv lock; cosign 3 key-based signing
  without Rekor needs `--use-signing-config=false`. Not done: applying the Terraform to a real AWS account (no
  account, D-043), the first release tag (the maintainer's), legal review of the placeholders (F11). Phase 5
  (distribution & launch) complete. PR #17, CI green (15 checks).
- 2026-10-03 — Public front page (the user asked for it after M11; D-045): `/` shows a landing page to signed-out
  visitors (`src/components/landing/`, built on the app's neutral tokens, system fonts and status colours, plain
  language), signed-in users are redirected as before; the sign-up pages show where the user is. Frontend 103 Vitest
  + 6 Playwright (new `landing.spec.ts`), lint, types and format clean; checked on the dev stack in both themes and at
  375 px. Not done: a pricing section (plans can be replaced per instance, so no numbers are hard-coded).

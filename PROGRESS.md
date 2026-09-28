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
| **2. Extraction engine** | Headless product: upload → storage → pipeline → LLM router → webhooks | M3 Storage & ingest 🟡 · M4 Pipeline & LLM router · M5 Webhooks | 🟡 |
| **3. Product UI** | Review workflow and template authoring in the dashboard | M6 Dashboard core · M7 Templates UI | ⬜ |
| **4. Commercial & insight** | Cloud billing, customer analytics, operator admin | M8 Billing (`ee/`) · M9 Dashboards | ⬜ |
| **5. Distribution & launch** | Self-host packaging, enterprise features, hardening, Cloud | M10 Self-host packaging & EE · M11 Hardening & Cloud | ⬜ |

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

### M3 Storage & ingest 🟡 (branch `m3-storage-ingest`)

Decisions: D-014, D-016, D-020, D-026 (python-multipart, redis-py, all-nullable schema, org default template).
Exit: a live API key can upload a PDF/image through `/v1`, the file lands in the configured BlobStore under the §8.3
key layout, an `extractions` row + `process_extraction` job are written in one transaction, and every read/list/
delete/approve/templates/usage endpoint works with RLS, idempotency and rate limits; Scalar at `/docs`; CI gates
breaking changes to `openapi/public.json`.

- ⬜ **Dependencies** — obstore, pypdfium2, python-multipart, redis (licences listed).
  *Proof: `check_licences.py`, `test_supply_chain.py`, `uv lock --check`, pip-audit.*
- ⬜ **BlobStore** — protocol (§8.1) with `put_stream` / `get_stream` / `get_bytes` / `delete_prefix` / `signed_get_url` /
  `healthcheck`; `file://` store (atomic writes, HMAC-signed `/files/<token>`, `attachment` for originals) and obstore
  S3 / GCS / Azure (`STORAGE_OPTIONS_JSON`, presigning via `STORAGE_PUBLIC_ENDPOINT`, D-014); key layout helpers
  (`org_<id>/ext_<id>/original.<ext>`, `pages/p001.jpg`, `text/p001.txt`).
  *Proof: `test_storage.py` — one contract suite run against local and S3 (SeaweedFS); GCS/Azure construction +
  offline presigning with test credentials; path traversal refused; `/files` token tamper/expiry/disposition.*
- ⬜ **Storage health** — doctor `storage` probe (write/read/delete), `/readyz` storage check, 503 `storage_unavailable`,
  CSP `img-src` gains the storage public endpoint. *Proof: `test_doctor.py`, `test_app.py`, upload test with a failing store.*
- ⬜ **Compose S3 profile** — `deploy/docker-compose.s3.yml` (SeaweedFS, Apache-2.0) overlaying either stack; SeaweedFS +
  Valkey in the test stack; CI starts SeaweedFS with `docker run` (D-020). *Proof: S3 suite green locally and in CI.*
- ⬜ **Template model** — Appendix B definition (Pydantic; ≤ 80 fields, depth ≤ 3, enum ≤ 100, description ≤ 300,
  instructions ≤ 2,000), committed meta-schema `templates/template.schema.json`, built-in `templates/invoice.json`
  upserted by `docextract migrate` as a published version. *Proof: `test_templates.py` (limits, meta-schema drift,
  migrate upsert is idempotent and versions on change).*
- ⬜ **Compiler** — definition → portable schema (§10.2/B.3): objects closed + all keys required, every field nullable
  (D-026), money/number → number, date → string with ISO hint, no `pattern`/`format`/`$ref`/`oneOf`.
  *Proof: `test_template_compiler.py` (golden output for the invoice template, portable-subset checker).*
- ⬜ **Rules engine** — B.4 rules (`sum_equals`, `add_equals` incl. `-` operands, `multiply_equals`, `date_order`,
  `regex`, `range`, `required_if`, `one_of_present`, `iso_currency`), type/format checks, `missing_required`, Decimal
  arithmetic with tolerances; shared vectors in `templates/rule_tests.json`. *Proof: `test_rules.py` runs every vector.*
- ⬜ **Migration 0003** — `templates`, `template_versions` (built-ins readable by all orgs, D-004), `extractions`,
  `extraction_results`, `idempotency_keys`; RLS on all. *Proof: `test_rls*.py` (every tenant table, unscoped query per
  new table), `test_migrations.py` (models ↔ migrations).*
- ⬜ **Upload** `POST /v1/extractions` — python-multipart push parser streaming into `BlobStore.put_stream`, SHA-256 while
  streaming, 20 MB cap (413 mid-stream), magic-byte sniffing (PDF/JPEG/PNG/WEBP/HEIC, 415 otherwise), filename
  sanitising, PDF page count with pypdfium2 under the process-wide lock (> 10 → 422; encrypted/corrupt → 1 page, D-014),
  `template` / `template_version` / `metadata` (JSON object ≤ 4 KB) / `webhook_url` (400 until M5, D-026), orphan blob
  deleted on any failure (D-020). *Proof: `test_extractions_upload.py` — oversize, spoofed MIME, unsupported type, too
  many pages, encrypted PDF, bad metadata, unknown template/version, storage down → 503, blob cleanup.*
- ⬜ **Credits + enqueue** — core `billing/` credits hook (`NoopCredits`: unlimited), test-key cap 50 pages/day per org
  (403 `test_key_limit_reached`), `process_extraction` (stub until M4) deferred in the same transaction as the row.
  *Proof: row ⇔ job atomicity test (rollback → neither), test-key cap test.*
- ⬜ **Read endpoints** — `GET /v1/extractions/{id}` (A.1 shape, `Retry-After: 3` while running), `GET /v1/extractions`
  (cursor pagination; status/template/date filters), `DELETE` (purge prefix + results, tombstone → 404),
  `POST …/approve` (optional corrected `data` validated against the compiled schema + rules), `GET …/pages/{n}` (404
  until M4, D-014), `GET /v1/templates` + `/{key}` (compiled schema), `GET /v1/usage` (Noop: unlimited, calendar month
  UTC). *Proof: `test_extractions_api.py` — cross-tenant 404, revoked key, insufficient scope per endpoint, pagination.*
- ⬜ **Idempotency** — `Idempotency-Key` per org, 24 h: same file hash → replay of the original response, different →
  409 `idempotency_conflict`; concurrent duplicates resolve to one extraction; expired keys purged by the scheduler.
  *Proof: replay / conflict / race / expiry tests.*
- ⬜ **Rate limits** — `/v1` per-org buckets (120/min, uploads 30/min, `GET /{id}` 600/min), 20/min per IP when
  unauthenticated, `RateLimit-Limit/Remaining/Reset` on every `/v1` response, 429 + `Retry-After`; Valkey backend
  (redis-py) behind `RATE_LIMIT_BACKEND=valkey`. *Proof: `test_ratelimit.py` against Postgres and Valkey.*
- ⬜ **Docs + contract** — Scalar API reference at `/docs` (vendored bundle, own CSP) over `/v1/openapi.json`; public
  spec snapshot regenerated; CI `api-contract` job runs `oasdiff breaking` against the base branch unless the PR has
  the `api-breaking` label. *Proof: `test_docs.py`; the job on this PR.*
- ⬜ **Docs-site** — storage configuration, API quick start (upload → poll), idempotency + rate-limit guide.

### M4 Pipeline & LLM router ⬜

- ⬜ Procrastinate `process_extraction` + full Appendix C.1 pipeline (claim, preprocess, route, classify, extract, parse, validate, escalate, decide, single-transaction persist)
- ⬜ Preprocessing: pypdfium2 render 200 DPI / ≤ 2,000 px, text-layer quality check (incl. PUA/control chars, D-020), EXIF transpose, pi-heif, Tesseract OSD
- ⬜ Provider adapters: OpenAI, Anthropic, Gemini, OpenAI-compatible, Fake; schema-translation tests for every built-in template
- ⬜ Router: fallback chain, retries only for transient errors, breakers (Postgres `provider_health`), cost cap, certified models, escalation kept separate (D-015)
- ⬜ `llm.yaml` (+ `providers:` block) and `pricing.yaml` with current model IDs/prices looked up from provider docs
- ⬜ Per-org concurrency slots, stale/stalled job recovery, graceful shutdown
- ⬜ Router tests: timeout → fallback; 3 providers down → job stays queued, no loss; breaker open/half-open/close; auth error skips retries + alerts; schema-invalid → repair → fallback
- ⬜ `docextract eval` on seed fixtures printing §16 metrics
- ⬜ Fixtures: born-digital PDF, scan without text layer, rotated photo, encrypted PDF, broken text layer, credit note, comma-decimal invoice, injected-instructions invoice
- ⬜ doctor LLM pings; OpenTelemetry + Prometheus metrics

### M5 Webhooks ⬜

- ⬜ Endpoints (`is_default`, D-016), envelope-encrypted secrets, signing (`X-DocExtract-Timestamp`, `X-DocExtract-Signature: v1=`)
- ⬜ SSRF guard: https only, DNS resolve, block private/loopback/link-local/CGNAT/metadata, re-check on connect, no redirects
- ⬜ `deliver_webhook` task, retry schedule (+1 m, +5 m, +30 m, +2 h, +6 h), auto-disable after 50, test event, delivery log, resend
- ⬜ Tests: each blocked range, redirects, signature against a reference implementation

## Phase 3 — Product UI

### M6 Dashboard core ⬜

- ⬜ Overview, documents (filters, export), review screen (page viewer, generated form, line-item grid, server-side validation, diff, approve, re-run), review queue with J/K/A/E
- ⬜ Upload playground, API keys, webhooks UI (delivery log, resend), settings (members, processing, retention)
- ⬜ Money as decimal strings on internal routes (D-017); FakeProvider banner
- ⬜ Playwright: login → upload → review → approve

### M7 Templates UI ⬜

- ⬜ Builder (field tree), rule editor, instructions, live portable-schema preview, test-on-sample
- ⬜ Publish / versioning / set default, template gallery, duplicate built-ins, auto-classify
- ⬜ All four built-in templates (invoice, credit note, receipt, purchase order)

## Phase 4 — Commercial & insight

### M8 Billing (`ee/`) ⬜

- ⬜ Plans seeded from config; entitlements (typed); 403 `feature_not_in_plan`
- ⬜ Credit ledger: reserve (per-org lock) / commit / release, renewal (expire + grant), top-ups, Free-plan monthly grant (D-018)
- ⬜ `PaddleBilling` in `ee/`: checkout, portal, webhooks (signature + idempotent `billing_events`), daily reconciliation
- ⬜ Billing UI, 402 handling in API + UI, nightly ledger invariant task
- ⬜ Tests: concurrent reservations cannot overdraw; failed jobs released; duplicate webhooks processed once
- ⬜ Decide BYO-storage plan (D-021)

### M9 Dashboards ⬜

- ⬜ Rollups (`usage_daily`, `field_corrections`) in the persist transaction + hourly backfill
- ⬜ Customer Overview, Quality (field correction rate), Usage pages (Recharts)
- ⬜ Operator `/admin`: business (MRR, churn, margin per org), operations (queue, failure codes, breakers, fallback rate, spend spike), tools (read-only impersonation, credit adjustments, overrides, requeue, provider kill-switch) — all audited

## Phase 5 — Distribution & launch

### M10 Self-host packaging & EE ⬜

- ⬜ Compose profiles (Caddy TLS profile), Helm chart (api, worker, scheduler; worker autoscaling via KEDA)
- ⬜ Ed25519 offline licence verification; `ee/` Alembic branch (D-018)
- ⬜ SAML and SCIM (`ee/`)
- ⬜ BYO storage (verification probe) and BYO LLM keys (core, entitlement-gated)
- ⬜ Grafana dashboard JSON; docs-site self-hosting + upgrade guides
- ⬜ `SECURITY.md`, `CONTRIBUTING.md`, `CLA.md`, `TRADEMARK.md` (legal placeholders marked for review)
- ⬜ Confirm audit-log export / custom roles scope (D-021)

### M11 Hardening & Cloud ⬜

- ⬜ §17 security checklist walked item by item, findings reported
- ⬜ Load test: 100 concurrent uploads; simulated primary-provider outage shows fallback
- ⬜ Backup/restore drill script; runbooks in `docs-site/ops/`
- ⬜ Terraform for AWS (§3.3); KMS decision (D-021); verify BYPASSRLS on RDS (D-020)
- ⬜ Release pipeline: GHCR images, cosign signing, SBOM, Helm chart publish

---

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

# CLAUDE.md — DocExtract

`ARCHITECTURE.md` is the specification. If this file and ARCHITECTURE.md disagree, ARCHITECTURE.md
wins — except where the **Decisions log** below records an approved deviation. If something is
ambiguous, contradictory or looks wrong: stop and ask; don't guess. Propose deviations (a different
library or pattern) with a short reason and wait for approval.

Progress is tracked in `PROGRESS.md` (whole roadmap, phased). Update it whenever a deliverable is done.

## Working method

- **One milestone per session**, in ARCHITECTURE.md §20 order (phases in `PROGRESS.md`).
  - Start: write the milestone checklist (deliverables + the tests that prove each).
  - End: report what was built, how to verify manually (exact commands/URLs), test results, and
    anything deferred or uncertain. Update `PROGRESS.md`.
- **Git**: one branch per milestone (`m<N>-<slug>`), small conventional commits
  (`feat:`, `fix:`, `chore:`, `docs:`, `test:`, `ci:`, `build:`), push and open a PR to `master`;
  the maintainer merges. Never commit secrets, `.env` files, `eval/golden/` documents or customer data;
  `eval/benchmark/` takes only fictional or openly licensed documents that pass `scripts/verify_eval_dataset.py`.
- **Definition of done**: `make test` passes locally · `docker compose up` works from a clean clone ·
  CI is green · the community build works with `ee/` deleted (CI job `community`).
- **Scope**: nothing from ARCHITECTURE.md §1.2 "Out" unless asked.

## Stack

| Area | Choice |
|---|---|
| Backend | Python 3.12, `uv` workspace (hash-pinned `uv.lock`), FastAPI + Uvicorn, SQLAlchemy 2.x async + asyncpg, Alembic, Pydantic v2, pydantic-settings, Procrastinate (worker connector: psycopg 3), structlog, orjson (Decimal-verbatim JSON), click (CLI), Authlib + joserfc, argon2-cffi, pyotp, cryptography, httpx, obstore (S3/GCS/Azure), pypdfium2, python-multipart (streaming uploads, D-026), redis-py (Valkey rate limits, D-026), Pillow + pi-heif (not pillow-heif — D-012) + pytesseract (OSD), PyYAML, official `openai` / `anthropic` / `google-genai` SDKs (their HTTP stack is `httpx2`), prometheus-client + OpenTelemetry (D-028), XlsxWriter (XLSX export, D-033), botocore (AWS KMS envelope keys, D-043) |
| Frontend | React + TypeScript (`strict`), Vite, TanStack Router + Query, Tailwind v4, shadcn/ui (Radix dialog/tabs), Recharts, `openapi-typescript` + `openapi-fetch` generated client |
| Infra | PostgreSQL 16+ (data + queue + rate limits + breaker state), BlobStore (local / S3 / GCS / Azure), Valkey (optional rate-limit backend), Mailpit (dev only), SeaweedFS (optional S3 profile + S3 test suite); the Cloud on AWS via Terraform (ECS Fargate, RDS, S3, ElastiCache, KMS, SES, CloudFront + WAF) |
| Tooling | ruff, mypy (strict on `src/`), pytest + pytest-asyncio, ESLint, Prettier, Vitest, Playwright (`frontend/e2e/`) |

**Forbidden dependencies**: PyMuPDF/fitz, LiteLLM or any LLM meta-router, MinIO in default Compose
files, pillow-heif (bundles GPL x265), anything licence-incompatible with dual licensing.
`backend/tests/test_supply_chain.py` enforces the Python side against `uv.lock`.
Before adding a dependency: check its licence and add it to `docs-site/licences.md`
(`scripts/check_licences.py` fails CI otherwise).

## Repo layout

```
backend/                     # uv workspace member: package `docextract` (AGPL-3.0)
  src/docextract/
    app.py                   # FastAPI factory (create_app)
    cli.py                   # docextract api|worker|scheduler|all|migrate [--check]|create-admin|doctor|eval
    config.py                # Settings (pydantic-settings, env prefix DOCEXTRACT_)
    doctor.py                # doctor checks registry + built-in checks
    errors.py                # APIError + Appendix A.2 error envelope handlers
    ids.py                   # UUIDv7 + Crockford-base32 public IDs
    jsonutil.py              # Decimal-safe JSON (loads parse_float=Decimal, dumps verbatim)
    logs.py                  # structlog JSON setup (stdlib loggers routed through it)
    middleware.py            # request id, security headers, access log (pure ASGI)
    requestctx.py            # request-id context var
    responses.py             # DecimalJSONResponse
    plugins.py               # docextract.plugins entry-point loader + PluginRegistry (routers, internal routers,
                             #   migrations, models, login guards, doctor checks, billing providers, the edition)
    edition.py               # community / enterprise / cloud; which ee/ features are on (licence state, grace)
    spa.py                   # serves the built SPA (frontend/dist) in production mode
    openapi_export.py        # writes openapi/public.json + openapi/internal.json
    pdf.py                   # PDFium access behind the process-wide lock (the pipeline renders under it too)
    evaluation.py            # `docextract eval`: runs the pipeline on case directories, §16 metrics
    api/                     # routers: v1 (public), internal (dashboard), health, docs (Scalar /docs,
                             #   /v1/openapi.json), spec.py (public/internal specs), limits.py (/v1 rate limits),
                             #   status.py (public /api/internal/status: extraction degraded, §18)
    db/                      # engine/session, Base, RLS helpers (+ admin_access policies, D-043), migration helpers,
                             #   tls.py (libpq TLS parameters for asyncpg and psycopg), bootstrap.py (`bootstrap-db`)
    queue/                   # Procrastinate app, JobQueue (defer_in_tx), tasks, runners
    storage/                 # BlobStore protocol, local_store (+ /files routes), obstore_store, keys (§8.3)
    extractions/             # /v1/extractions routes, streaming upload, multipart reader, sniffing, service,
                             #   actions (approve/correct/re-run/delete, shared by /v1 and the dashboard), dashboard
                             #   (/api/internal/extractions + /validate), wire (decimal strings, D-017), export
                             #   (CSV/XLSX), retention (hourly purge)
    templates/               # definition model, compiler (portable schema), rules engine, patterns (RE2 for `regex`
                             #   rules, D-035), built-ins, /v1/templates, internal_routes (read-only
                             #   /api/internal/templates for pickers), authoring + authoring_routes (the builder's
                             #   /api/internal/org/templates: drafts, publish, archive, compile preview), testing
                             #   (test on sample: `templates.run_test` task, D-035)
    llm/                     # base (types, error taxonomy), config (llm.yaml/pricing.yaml, both shipped here),
                             #   schema_translate, router, breakers (provider_health), pricing, runtime,
                             #   providers/ (openai, anthropic, gemini, openai_compat, fake), models (llm_calls)
    pipeline/                # preprocess, prompting + prompts/*_NNN.md, engine (DB-free), worker (claim/persist), sweep
    analytics/               # rollups (usage_daily, field_corrections, usage_breakdown_daily, processing_times_daily)
                             #   written in the persist transaction, backfill (hourly gap filling), routes (overview
                             #   + p50/p95), insights (/api/internal/org/quality, /usage, /usage/export)
    admin/                   # operator console /api/internal/admin (platform admins, 404 otherwise): metrics
                             #   (business, operations; admin-role reads), tools (impersonation, credits, plan
                             #   overrides, re-queue, kill-switch, operator log; app-role writes, audited)
    observability/           # metrics (Prometheus, own listener), tracing (OpenTelemetry), cloudwatch (queue depth as
                             #   Embedded Metric Format for ECS autoscaling)
    security/                # envelope (Keyring: master key or AWS KMS, D-043), kms (botocore client), rotation,
                             #   tokens (signed payloads)
    storage/ (M10)           # byo (validation, SSRF guard, StoreResolver: every document's store, /files/byo links),
                             #   models (storage_configs), settings_routes (/api/internal/org/storage)
    llm/ (M10)               # byo (OrgKeyring: organizations' own keys → Router.for_org), credential_routes
                             #   (/api/internal/org/llm-keys), models.LlmCredential, egress (SSRF-guarded transport for
                             #   organizations' own base URLs, M11)
    webhooks/                # models, service (events → deliveries), delivery (task), sender + ssrf (the only
                             #   outbound HTTP to customer URLs), signing, routes (/api/internal/org/webhooks)
    billing/                 # plans (plans.yaml → `plans` at migrate), entitlements (403 feature_not_in_plan /
                             #   plan_limit_reached), credits (Charge per run; NoopCredits | LedgerCredits), ledger
                             #   (lots, grants, expiry), provider (BillingProvider protocol), fake (dev provider),
                             #   mirror (subscriptions + top-ups), service (checkout/plan changes/webhooks/reconcile),
                             #   maintenance (sweep, ledger check), internal_routes (/api/internal/org/billing),
                             #   provider_routes (/billing/webhooks/<provider>, fake pages), routes (/v1/usage)
    static/scalar/           # vendored Scalar bundle (scripts/vendor-scalar.sh)
    auth/ orgs/ email/       # orgs/settings_routes: processing + retention settings; orgs/roles (custom roles: list,
                             #   resolve, grant rules), orgs/security_routes (require 2FA); auth/guards (login guards)
  migrations/                # Alembic (forward-only; revision ids 0001, 0002, …)
  tests/
ee/                          # uv workspace member: package `docextract_ee` (LICENSE-EE); billing_paddle/ (Paddle
                             #   client, webhook verification, checkout page; registered in cloud mode); licensing/
                             #   (Ed25519 keys: token, keys, status + doctor check, console route, `python -m` tool);
                             #   models.py + migrations/versions/ee_NNNN (the `ee` Alembic branch); deps (feature_org);
                             #   domains/ (verified domains), sso_saml/ (protocol on signxml, routes, enforcement guard),
                             #   scim/ (service, /scim/v2 routes, manage_routes), audit_export/, roles/ (custom role
                             #   CRUD), provisioning.py (accounts + memberships from the IdP)
frontend/                    # React SPA (Vite); build output frontend/dist served by FastAPI; e2e/ (Playwright);
                             # src/components/landing/ (the public front page at `/`, D-045)
templates/                   # builtin/<key>.json, template.schema.json (meta-schema), rule_tests.json (vectors)
openapi/                     # public.json (public API snapshot), internal.json (dashboard client)
eval/                        # seed/ (canned Fake answers) + benchmark/ (shared model benchmark): committed;
                             # golden/ (real / unverified-licence documents): gitignored — see eval/README.md
deploy/                      # docker-compose.yml (self-host), docker-compose.dev.yml (dev overlay),
                             # docker-compose.s3.yml (SeaweedFS overlay for either), docker-compose.test.yml
                             # (test Postgres + SeaweedFS + Valkey + `tests`), postgres/init, .env.example, caddy/
                             # (Caddyfile of the `caddy` profile), helm/docextract (chart; ci/ values + smoke Postgres),
                             # grafana/docextract.json, prometheus/ (alerts.yml + promtool tests; the chart's
                             # files/prometheus-alerts.yml is its copy), postgres/test-tls (generated TLS fixtures),
                             # terraform/aws (the Cloud: module, examples/production, tests/ with mocked providers)
docs-site/                   # product docs (Markdown): self-hosting, upgrading, licensing, sso, scim, …, licences.md,
                             # subprocessors.md; ops/ (runbooks, alerts, releasing, load testing, security review)
scripts/                     # strip-ee.sh, test-community.sh, check_licences.py, check_coverage.py,
                             # smoke-image.sh, smoke-compose.sh, smoke-caddy.sh, smoke-helm.sh, e2e-server.sh,
                             # e2e-enterprise.py + e2e-saml-idp.py (Playwright SSO), vendor-scalar.sh, make_seed_fixtures.py,
                             # build_eval_dataset.py, build_image_eval_cases.py, verify_eval_dataset.py,
                             # fetch_eval_receipts.sh (+ normalize_sroie_dates.py), load-test.sh + loadtest.py,
                             # backup-restore-drill.sh + backup_restore_drill.py, release_version.py,
                             # make_test_tls.py + start-tls-postgres.sh, update_disposable_domains.py
.github/                     # workflows/ci.yml, workflows/api-contract.yml (oasdiff), workflows/release.yml (tag →
                             # signed multi-arch images, SBOMs, chart), workflows/nightly-eval.yml; SHA-pinned actions;
                             # dependabot.yml (3-day cooldown)
compose.yaml                 # dev stack = deploy/docker-compose.yml + deploy/docker-compose.dev.yml
Dockerfile                   # one image; targets: runtime (default), dev
SECURITY.md CONTRIBUTING.md CHANGELOG.md CLA.md TRADEMARK.md   # CLA / TRADEMARK: placeholders pending legal review
```

## Commands

Prerequisites: `uv` ≥ 0.11, Docker with Compose v2.20+, Node ≥ 22 (CI/Docker use Node 24 LTS).
Python 3.12 is provisioned by `uv` automatically.

```sh
make help             # list targets
make setup            # uv sync --all-packages (Python 3.12 venv) + npm ci
make dev              # docker compose up --build: Postgres, app (`all`, hot reload), Vite, Mailpit
                      #   app http://localhost:8000 · SPA (Vite) http://localhost:5173 · Mailpit http://localhost:8025
                      #   host ports: DOCEXTRACT_DEV_{APP,VITE,MAILPIT,PG}_PORT (Postgres defaults to 5433)
make down             # docker compose down
make test             # test-backend + test-frontend
make test-db          # test services (deploy/docker-compose.test.yml): Postgres 55432, SeaweedFS S3 58333, Valkey 56379
make test-backend     # test-db + pytest (backend/tests, ee/tests)
make test-community   # copy of the repo with ee/ deleted → core suite (what CI's `community` job does)
make test-docker      # backend suite inside the dev image (Tesseract included, nothing skipped)
make test-frontend    # vitest
make test-e2e         # Playwright: builds the SPA, scripts/e2e-server.sh (fresh DB, demo seed, `all`): review + template builder
make coverage         # pytest --cov + scripts/check_coverage.py (80 % per package once it exists)
make lint             # ruff check + ruff format --check + eslint + prettier --check
make fmt              # ruff format + ruff check --fix + prettier --write
make typecheck        # mypy (strict) + tsc
make openapi          # regenerate openapi/*.json, templates/template.schema.json, frontend/src/api/schema.d.ts
make api-diff         # oasdiff breaking-change check of openapi/public.json vs origin/master (as CI does)
make migrate          # docextract migrate against the dev database
make smoke            # docker compose up from scratch, check API + Vite proxy, tear down
bash scripts/smoke-caddy.sh   # the self-host stack behind the `caddy` profile (HTTPS on 127.0.0.1:8443)
bash scripts/smoke-helm.sh    # the Helm chart on a throwaway kind cluster (needs kind, helm, kubectl)
bash scripts/load-test.sh     # 100 concurrent uploads, the primary provider fails mid-run (needs make test-db)
bash scripts/backup-restore-drill.sh   # seed, dump as the admin role, restore, serve, verify (needs make test-db, Docker)
make audit            # uv lock --check, pip-audit, npm audit --omit=dev, licence list check
```

Direct invocations:

```sh
uv run pytest backend/tests -k rls -x          # subset of backend tests
uv run docextract doctor                        # config / DB / migrations / RLS / encryption / email / Tesseract
uv run docextract create-admin --email a@b.c --org-name Ops   # verified platform admin (+ org); password prompted
docker compose exec app docextract create-admin --demo       # demo org, owner@example.com / password, live key
uv run docextract rotate-keys [--dry-run]       # re-wrap stored secrets (new master key, onto KMS, another KMS key)
uv run docextract bootstrap-db                  # roles + database as a managed PostgreSQL's master user (BOOTSTRAP_*)
uv run docextract migrate --check               # exit 1 until the database is at every branch's head (app role)
uv run python -m docextract_ee.licensing keygen|issue|inspect   # Enterprise licence keys (docs-site/licensing.md)
uv run ruff check . && uv run mypy              # lint + types (mypy config in pyproject.toml)
cd frontend && npm run dev | npm test | npm run lint | npm run typecheck | npm run gen:api | npm run test:e2e
docker compose -f deploy/docker-compose.yml --env-file deploy/.env up -d   # self-host production stack
docker compose -f compose.yaml -f deploy/docker-compose.s3.yml up          # dev stack on SeaweedFS (export
                                                # DOCEXTRACT_S3_ACCESS_KEY_ID / _SECRET_ACCESS_KEY first)
curl -H "Authorization: Bearer $KEY" -F file=@x.pdf http://localhost:8000/v1/extractions   # upload
bash scripts/vendor-scalar.sh                   # re-vendor the pinned Scalar bundle (bump VERSION + INTEGRITY)
uv run docextract eval --model fake:seed        # pipeline + §16 metrics on eval/seed, offline (docs-site/llm.md)
uv run docextract eval --model openai:gpt-6-luna --cases eval/golden   # a real model on the golden set (costs money)
uv run python scripts/make_seed_fixtures.py     # regenerate eval/seed (commit the result)
uv run python scripts/verify_eval_dataset.py    # provenance + labels of eval/benchmark (also in the test suite)
bash scripts/fetch_eval_receipts.sh             # 50 real SROIE receipts into eval/golden/ (local only, never committed)
uv run python scripts/release_version.py bump|check|notes 1.2.0   # version fields, changelog (docs-site/ops/releasing.md)
cd deploy/terraform/aws && terraform init -backend=false && terraform test   # mocked providers, no AWS account
docker run --rm --entrypoint promtool -v "$PWD/deploy/prometheus:/rules:ro" prom/prometheus:v3.15.0 test rules /rules/alerts.test.yml
```

Tests needing the Tesseract binary are marked `requires_tesseract` and skip locally when it is
missing (`sudo apt install tesseract-ocr tesseract-ocr-osd` / `brew install tesseract`, or `make test-docker`);
the S3 (SeaweedFS), Valkey and TLS-PostgreSQL tests skip locally when `make test-db` isn't running (`require_service`;
`make test-db` also generates the gitignored TLS fixtures).
CI always runs all of them.

Local quirks: on this workstation (macOS arm64 since 2026-09-29) `psql`/`node` are lerd shims and `psql`
runs inside another container (its `127.0.0.1` is not the host) — use Python/asyncpg or `docker exec` to
reach the test database. `uv`/`tesseract` come from Homebrew (`/opt/homebrew/bin`), the Docker CLI from
`~/.docker/bin`. Host port 8025 is taken (gvproxy): run the dev stack / `make smoke` with
`DOCEXTRACT_DEV_MAILPIT_PORT=18025`. System `python3` is 3.9 — use `uv run python`.
If the host clock is wrong, apt in the image build fails with "Release file … not valid yet":
build with `DOCEXTRACT_APT_CHECK_DATE=false` (Compose) or `--build-arg APT_CHECK_DATE=false`.

## Conventions

**Python**
- Settings only via `docextract.config.get_settings()`; every env var is prefixed `DOCEXTRACT_`
  (including variables interpolated into `llm.yaml`).
- Core never imports `docextract_ee` (ruff `TID251` + `test_core_never_imports_ee`). `ee/` plugs in
  through `docextract.plugins` entry points calling `register(registry: PluginRegistry)`. Its routes are always
  registered (dashboard ones with `add_internal_router`: under `/api/internal`, CSRF, exported to internal.json) and
  check their feature per request (`docextract_ee.deps.feature_org`); ee features (`sso`, `scim`, `audit_export`,
  `custom_roles`) need the edition (`docextract.edition`: cloud, or a licence) *and* the plan — `Entitlements.has` /
  `.require` check both. Its tables live in the `ee` Alembic branch (`ee_NNNN`, independent of core; `migrate` runs core
  first). App-level tests of ee features are `backend/tests/test_ee_*.py` (`pytest.importorskip("docextract_ee")`
  first); the `enterprise` fixture / `use_edition()` set the edition.
- Tenant data is only touched inside `tenant_session(db, org_id)` / `scoped_session(db, org_id=…,
  user_id=…)` (sets `app.org_id` / `app.user_id` with `set_config(..., true)` in the transaction);
  internal routes use `OrgContext.session()`. The admin engine (BYPASSRLS role) is used only by
  migrations, `rotate-keys`, platform-admin analytics and scheduler cross-tenant tasks, explicitly.
- Every tenant table has an `organization_id` column and calls `enable_tenant_rls()` in its
  migration; user-owned tables (`user_id`) call `enable_user_rls()`; pre-auth lookups are
  `create_lookup_function()` (SECURITY DEFINER, ids only). `test_every_tenant_table_has_rls` and
  `docextract doctor` enforce RLS on both kinds.
- Internal routes: session cookie auth (`CurrentUser`), org from `X-DocExtract-Org` via
  `require_permission(Permission.X)` (matrix in `auth/permissions.py`, D-024; `OrgContext.can()` also resolves custom
  roles; granting a role goes through `orgs.roles.resolve_grant` / `can_grant`: nobody hands out a permission they
  don't hold; organizations requiring 2FA refuse members without it unless `allow_without_two_factor`); the CSRF dependency
  sits on the whole internal router. Public `/v1` routes use `require_scope("…", bucket=…)` (API key +
  per-org rate-limit bucket `default`/`upload`/`poll`; `RateLimit-*` headers come from middleware).
- `/v1` handlers that return data build the body themselves and return `DecimalJSONResponse` (money in
  `data` is exact); the Pydantic models in `extractions/schemas.py` only document the contract. The
  public contract is `openapi/public.json`: additive changes only (CI `api-contract`, `make api-diff`).
- Storage: only through `BlobStore`; keys from `storage/keys.py`; originals get `content_disposition="attachment"`;
  storage failures are `StorageUnavailableError` → 503 `storage_unavailable`. A document's files live in the store it
  was written to (`extractions.storage_config_id`: NULL = the platform's, else the organization's own bucket): get it
  with `StoreResolver.get(session, config_id)` (`app.state.stores`, `resources().stores`) inside the organization's
  transaction, new uploads with `for_uploads`, browser links with `stores.signed_url(...)` (BYO objects stream through
  `/files/byo/<token>`). `blob_store` alone is only for platform-store work (health, the orphan sweep). PDFium only
  under `docextract.pdf.PDFIUM_LOCK`.
- LLM calls only through `Router.run(purpose, request, accept, budget)` — for an organization's documents the router
  from `resources().byo_llm.router(session, org_id, ent)` (its own keys, M10; `CallRecord.byo` → `llm_calls.byo`,
  `usage_daily.byo_llm_cost_usd`; platform spend = `llm_cost_usd − byo_llm_cost_usd`): adapters
  never retry (SDK `max_retries=0`), raise the `llm/base.py` error taxonomy (`retryable` / `unavailable`), and
  receive the *portable* schema (they translate it). Model output is parsed with `jsonutil.loads` (Decimal) —
  never from SDK objects that went through float. Prompts are files `pipeline/prompts/<name>_NNN.md` with
  `PROMPT_VERSION`; changing one means a new version and an eval run. Every attempt becomes an `llm_calls` row.
- Pipeline outcomes: document problems → `PipelineFailure(code)` (persisted, no retry); route unavailable →
  re-defer with backoff (`_unavailable`); infrastructure errors propagate (Procrastinate retries, the last attempt
  fails the extraction). Persist results, status, rollups and credits in one `tenant_session`.
- Webhooks: events are enqueued with `webhooks.service.enqueue_extraction_event(session, job_queue, …)` inside the
  transaction that changes the extraction; HTTP to customer URLs goes only through `webhooks.sender.post` (SSRF
  guard, IP pinning, no redirects). Tests use `tests/webhookutil.py` (a real local HTTP/HTTPS receiver).
- Template `regex` rules compile and run only through `templates/patterns.py` (RE2: linear time, no backreferences
  or lookarounds, D-035). Org templates change only through `templates/authoring.py` (one draft per template,
  saved with its `revision`; publishing makes it immutable); a key resolves to the org's own template only once
  it has a published version.
- Tests of the LLM layer use `tests/pipelineutil.py` (`fake_llm`, `pipeline_resources`, `run_pipeline`) and
  scripted `FakeProvider.queue(...)`; adapters are tested against `httpx2.MockTransport` (openai, anthropic) /
  `httpx.MockTransport` (google-genai).
- Billing (D-037): plan checks go through `billing.entitlements` (`entitlements(session, settings, org_id)` →
  `.require(feature)` / `.check_limit(...)`; `UNLIMITED` without billing). Pages are reserved, committed and
  released through `Credits` with a `Charge` (`Charge.extraction(id, run)` / `Charge.template_test(id, test_id)`)
  in the transaction that enqueues or finishes the work; the ledger is append-only (corrections are `adjust`
  rows). Provider truth arrives only as `SubscriptionSnapshot` / `TopupPurchase` through `BillingService.process_event`
  (idempotent on the event id) or the reconciliation; never from a checkout redirect.
- Dashboards (M9): pages read rollups, never scans of `extractions` (except indexed "waiting now" counts); a new
  per-run metric is written in the persist transaction (`rollups.record_usage(..., origin=, duration_s=)`) and, if
  derivable, filled by `analytics/backfill.py`. The operator console reads across tenants with the admin engine
  (`admin/deps.py` `AdminDb`) and writes only through the app role in the organization's `tenant_session`, recording
  `operator.*` audit entries in that organization's log (D-039). Impersonation is a session attribute: `resolve_org`
  returns a `read_only` `OrgContext`, and `require_permission` refuses unsafe methods for it.
- Secrets at rest: `Keyring.encrypt(value, context="<table>.<column>:<row id>")`; register the
  column in `security/envelope.py` `ENCRYPTED_COLUMNS` (with its context prefix) so `rotate-keys` re-wraps it. With
  `KMS_KEY_ARN` the data key is KMS-wrapped (blob version 2); the keyring API stays synchronous (KMS calls happen on
  writes and on a value's first read per process, cached five minutes).
- Database URLs carry libpq's TLS parameters (`sslmode`, `sslrootcert`, …); build engines with `Database(url,
  ca_pem=settings.database_ca_cert_pem)` / `app_database` / `admin_database` and psycopg conninfo with
  `config.psycopg_conninfo(url, ca_pem)` — never hand a raw URL to a driver.
- Row-Level Security for the admin role is the `admin_access` policy (`db/rls.py`, D-043), added by the RLS helpers;
  hand-written policies need `ensure_admin_rls_access()` in their migration. Never require BYPASSRLS.
- Outbound HTTP to URLs an organization chooses goes through an SSRF guard at every connection: webhooks via
  `webhooks.sender.post`, LLM gateways via `llm.egress.guarded_client` (the HTTP clients' own request logs stay off).
- Alerts (`deploy/prometheus/alerts.yml`) query existing metrics and link to a `docs-site/ops/` section; copy the file
  into the chart's `files/` (`test_ops_docs.py` checks both).
- Identity providers (ee/, D-041): SAML and SCIM act only on email addresses of the organization's verified domains
  (`domains.service`); accounts and memberships they create go through `docextract_ee.provisioning`; password and OIDC
  sign-ins pass the plugins' login guards (`auth/guards.check_login`) after the credentials check out.
- Emails: enqueue an `email` queue task that mints any link token itself; tokens go in the URL
  fragment (`#token=`), never in job args, logs or query strings.
- Time: call `docextract.clock.utcnow()` (tests freeze it).
- IDs: UUIDv7 primary keys (`docextract.ids.uuid7`); public IDs are `<prefix>_<26 Crockford base32>`.
- Money: `Decimal` only — never `float`. Parse JSON with `jsonutil.loads` (`parse_float=Decimal`);
  emit with `jsonutil.dumps` / `DecimalJSONResponse`. Endpoints returning money must return a
  `DecimalJSONResponse` explicitly (FastAPI's own encoders turn Decimal into float or string).
- Errors: raise `APIError(status, code, message, **extra)`; public codes come from Appendix A.2.
  Every response carries `X-Request-Id`.
- Jobs: enqueue with `JobQueue.defer_in_tx(session, task, ...)` inside the same transaction as the
  row write; task args always carry `org_id`.
- Migrations are forward-only (no downgrade bodies); revision ids are zero-padded sequence numbers.
- Model names and prices live only in `llm.yaml` / `pricing.yaml`.
- Tests: pytest-asyncio auto mode; DB tests run against real Postgres with the real app role (RLS on).
  Browser-like API tests use `tests/authutil.py` (`browser`, `signed_in`, `mailbox`, `freeze_clock`) and, for the
  dashboard, `tests/dashboardutil.py` (`make_world`, `join`, `process`);
  OIDC tests use the in-process provider in `tests/oidc_mock.py`.

**TypeScript**
- `strict`; ESLint + Prettier; API types come only from the generated client (`npm run gen:api`).
  The client adds `X-CSRF-Token` itself; org-scoped calls pass `params: orgHeader(slug)`.
- Signed-in pages live under `routes/_authed` (session guard); org pages under `/o/$slug`.
  Component tests use `src/test/render.tsx` (`renderRoute`, `mockApi`).
- Money arriving from the internal API is a decimal string (D-017); never convert it to `number`. Backend side:
  document data crosses the internal API through `extractions/wire.py` (`to_wire` / `from_wire`).
- Page images and originals come from `GET /api/internal/extractions/{id}/files` (signed URLs): an `<img>` can't
  send `X-DocExtract-Org`. Shared pure helpers live in `src/lib/`, query options in `src/hooks/` (component files
  export components only — react-refresh). Vitest multipart uploads use `recordUploads()` (`src/test/render.tsx`): Node's fetch can't read jsdom's File/FormData.

## Decisions log

Approved 2026-09-28 unless noted. "Q" numbers refer to the M1 kickoff review.

| ID | Decision |
|---|---|
| D-001 | Compose split: `deploy/docker-compose.yml` = self-host production; `deploy/docker-compose.dev.yml` = dev overlay (reload, Vite, Mailpit, dev-only keys); root `compose.yaml` includes both so `docker compose up` = dev. `docker-compose.s3.yml` overlays either (M3). Caddy is an opt-in profile (M10). (Q1) |
| D-002 | All env vars prefixed `DOCEXTRACT_`, including `llm.yaml` interpolation variables. (Q2) |
| D-003 | Two DB roles and URLs: `DOCEXTRACT_DATABASE_URL` (app role: owns nothing, no BYPASSRLS) and `DOCEXTRACT_ADMIN_DATABASE_URL` (`docextract_admin`: owns tables, BYPASSRLS). Tenant tables use `FORCE ROW LEVEL SECURITY`. Compose/CI create roles with an init script; `doctor` verifies the app role cannot bypass RLS. (Q3) |
| D-004 | Pre-org lookups: narrow `SECURITY DEFINER` functions for auth lookups; second GUC `app.user_id` for a user's own memberships; every task carries `org_id`; denormalized `organization_id` on `template_versions` and `extraction_results`; rows with `organization_id IS NULL` readable by all orgs, writable only by admin. (Q4) |
| D-005 | Transactional enqueue: `JobQueue.defer_in_tx` calls Procrastinate's `procrastinate_defer_jobs_v1()` SQL function on the SQLAlchemy/asyncpg connection. Workers use Procrastinate's `PsycopgConnector` (psycopg 3, LGPL-3.0, unmodified). Procrastinate's schema is vendored into Alembic; version pinned; contract test proves SQL-deferred jobs run. (Q5) |
| D-006 | Procrastinate app, schema and real worker/scheduler processes are built in M1 (heartbeat task); pipeline tasks stay in M4. (Q6) |
| D-007 | M1 login page is UI only; wired to the backend in M2. (Q7) |
| D-008 | Also export `openapi/internal.json` (committed, drift-checked, no breaking-change gate); the dashboard client is generated from it with `openapi-typescript` + `openapi-fetch`. (Q8) |
| D-009 | Extra deps approved: click, orjson, PyYAML, cryptography, httpx, argon2-cffi, pyotp. Hand-rolled: UUIDv7, Crockford base32 public IDs, magic-byte sniffing. (Q9) |
| D-010 | One branch + PR per milestone; the maintainer merges. The repo is public (acknowledged). (Q10) |
| D-011 | `make test` runs on the host via uv against a throwaway Postgres container; Tesseract tests skip locally when the binary is missing and always run in CI / `make test-docker`. (Q11) |
| D-012 | `pi-heif` (decode-only; libheif + libde265, LGPL-3.0) replaces `pillow-heif`, whose wheels bundle libx265 (GPL-2.0). |
| D-013 | M2: role→permission matrix proposed at M2 start; current org lives in the URL (`/o/{slug}`, header on internal routes); OIDC providers are instance-wide (env); HTTPS `PUBLIC_BASE_URL` required except localhost (startup + doctor); `create-admin --demo` refused in cloud mode and on non-localhost base URLs unless `--insecure-demo`. (Q12–Q16) |
| D-014 | M3: template model + compiler + rules engine move into M3; page redirect returns 404 until M4; `/v1/usage` on Noop = unlimited (self-host period = calendar month UTC); encrypted/corrupt PDFs accepted with a 1-page reservation and failed by the pipeline with the exact code; idempotency per org, keys kept 24 h (same hash → replay, different → 409); `GET /v1/extractions/{id}` has its own larger rate-limit bucket; `DOCEXTRACT_STORAGE_PUBLIC_ENDPOINT` for presigning + CSP `img-src`; Scalar bundle vendored; test-key cap is per org. (Q17–Q23) |
| D-015 | M4: `llm.yaml` gets a `providers:` block (named instances: type, base_url, api_key_env); certification = `certified` flag + eval-report ref per model in `pricing.yaml`; `certified_models_only` defaults true in cloud, false in self-host; FakeProvider auto-route only in self-host; route exhausted by unavailability → re-defer with backoff (no retry consumed) up to 24 h, then `provider_unavailable` + release; all-deterministic failures → `extraction_failed`; cost cap before any valid result → `extraction_failed`; per-org concurrency via N advisory-lock slots on a dedicated connection (else re-defer 15 s); retryable errors reset status to `queued` before re-raise + scheduler task retries Procrastinate stalled jobs (heartbeat). (Q24–Q29) |
| D-016 | M5: `webhook_endpoints.is_default` (one per org); upload with `webhook_url` and no default endpoint → 400 `invalid_webhook_url`; `webhook_deliveries` gets `url` + nullable `endpoint_id`. (Q30) |
| D-017 | M6: internal API sends money as decimal strings; public API keeps JSON numbers (A.1). (Q31) |
| D-018 | M8/M10: core Alembic owns every §7 table (billing included; ledger + entitlements live in core `billing/`), `ee/` ships its own Alembic branch via the plugin entry point; `ee/` is installed in the single image and activated only by cloud mode or a valid licence key, `--build-arg EDITION=community` strips it; SES via its SMTP endpoint (`EMAIL_BACKEND=ses` ≡ smtp); Free plan's 50 pages granted monthly by a scheduler task on the org's signup anniversary; LICENSE-EE / CLA.md / TRADEMARK.md are placeholders marked "requires legal review"; worker autoscaling via an optional KEDA PostgreSQL scaler. (Q34, Q35, Q36-SES, Q37–Q39) |
| D-019 | Interpretations: §7 is the minimum column set (timestamps, token hashes, and the tables the spec mentions but §7 omits — `provider_health`, `org_credit_locks`, rate-limit and idempotency tables — are added); RLS uses `app_current_org_id()` = `NULLIF(current_setting('app.org_id', true), '')::uuid` so an unset org sees no rows; claim query is `WHERE id = :id AND (status='queued' OR (status='processing' AND started_at < now() - interval '15 minutes'))`; FastAPI's default 422 → 400 `invalid_request`; `meta.schema_version` is a constant response-format version; `TELEMETRY_ENABLED` is a no-op until an endpoint is chosen; model IDs/prices are looked up from provider docs in M4. |
| D-020 | Risk mitigations: verify BYPASSRLS on managed Postgres in M11 (fallback: ownership bypass without FORCE on admin-only paths); process-wide lock around all pdfium calls; private-use/control chars count as non-printable in the text-layer check; SeaweedFS runs via a `docker run` step in CI; orphan-blob cleanup (pre-generated key, delete on failure, periodic sweep); `/tmp` is a writable tmpfs under the read-only root FS. |
| D-021 | **Open** (ask at the milestone): ~~which plan gets BYO storage~~ (Scale + Enterprise, D-037); ~~audit-log export and custom roles~~ (both in M10, D-041); ~~where KMS support lives~~ (core, D-043) (Q36). |
| D-022 | M1 build choices (1/2): hatchling build backend for workspace members; `.python-version` = 3.12; Node 24 LTS in Docker/CI (local Node ≥ 22 works); Tailwind v4; Postgres 16 in CI/Compose (the minimum supported); base images pinned by digest; `all` role runs the Procrastinate worker (all queues, incl. periodic tasks) inside the API process lifespan so uvicorn owns signals and hot reload; `worker`/`scheduler` run standalone Procrastinate workers (scheduler = `maintenance` queue + admin DB access). |
| D-023 | M1 build choices (2/2): **TypeScript 5.9** (typescript-eslint supports < 6.1 and openapi-typescript needs 5.x; TS 7 later); SQLAlchemy **2.1** (current 2.x line, same 2.0-style async API); FastAPI ≥ 0.141 keeps included routers nested, so OpenAPI export walks `fastapi.routing.iter_route_contexts`; Procrastinate's `with_connector` copy breaks periodic tasks, so `open_queue()` opens the one module-level app on its own psycopg pool; the SPA is Starlette's router *default* handler (real routes keep 405s, backend prefixes keep JSON 404s); dev Postgres published on 5433 to avoid local 5432 clashes; Dockerfile `APT_CHECK_DATE` build arg (default strict) for hosts with a skewed clock. |
| D-024 | M2: **role → permission matrix approved as proposed** (source of truth `backend/src/docextract/auth/permissions.py`, mirrored in `docs-site/roles.md`); **signup is open on every instance** (no signup-mode setting); npm **`qrcode`** renders 2FA QR codes. Interpretations: login is blocked until the email is verified (accepting an invitation or an IdP-verified email counts); 10 single-use TOTP recovery codes; `ENCRYPTION_MASTER_KEY` is required; `docextract rotate-keys` re-wraps data keys, old keys listed in `DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS`; internal routes take the org slug in `X-DocExtract-Org`; email tokens travel in the URL fragment and are generated inside the email task (never stored in plaintext, never in job args); email goes through the `email` queue; the Postgres rate limiter is pulled into M2 for login throttling (M3 adds `/v1` limits + Valkey); user-level audit rows (no org) are insert-only for the app role; accepting an invitation requires the signed-in email to match; Microsoft's `email` claim counts as verified only with `xms_edov`; API keys belong to the org; a user with no org is sent to onboarding to create one (registration creates no org). |
| D-025 | M2 build choices: Authlib provides the OIDC protocol pieces (PKCE, ID-token claim validation) and joserfc (Authlib's JOSE backend, BSD-3) verifies signatures; discovery/JWKS/token calls use httpx directly because Authlib 1.8 deprecates its plain-httpx client integration (moving to a new `httpx2` package); ID tokens accept asymmetric algorithms only. Password policy: 10–256 characters, no composition rules. TTLs: verification link 48 h, reset link 1 h, invitation 7 days, 2FA login step 5 min, OIDC state 10 min. Settings ignore empty env vars (`env_ignore_empty`) so Compose `${VAR:-}` placeholders mean unset. Procrastinate 3.10 keeps a closed external pool after `close_async`; `open_queue()` forgets it so the queue can reopen in one process. Coverage traces greenlets (`concurrency = ["greenlet", "thread"]`), otherwise SQLAlchemy asyncio code is under-reported. React Query 5.10x deprecates `ensureQueryData`/`fetchQuery`: route guards use `queryClient.query()`. ESLint allows throwing TanStack Router's `Redirect`/`NotFoundError`. |
| D-026 | M3 (approved 2026-09-29): **python-multipart** (Apache-2.0, pure Python push parser) replaces `streaming-form-data` for streaming uploads — the latter ships no Linux arm64 wheels (arm64 Docker hosts, Graviton); **redis-py** (`redis`, MIT) is the client for the optional Valkey rate-limit backend; the template compiler makes **every field nullable** in the portable schema (`required` is enforced by validation → `missing_required`, never by forcing the model to invent a value); an upload without `template` uses the org's `default_template` processing setting, which starts as the built-in `invoice` (`auto` only when requested). Interpretations: `DELETE /v1/extractions/{id}` purges files + results and keeps a metadata tombstone (usage, audit), 404 afterwards; `GET /v1/extractions/{id}` bucket 600/min per org, uploads 30/min, other `/v1` calls 120/min, unauthenticated 20/min per IP; `webhook_url` is refused with `invalid_webhook_url` until M5 (no default endpoint can exist yet, D-016); only the `invoice` built-in ships in M3 (the other three in M7). |
| D-027 | M3 build choices: the Scalar bundle (4.3 MB, MIT) is committed in `static/scalar/`, pinned by npm SHA-512 in `scripts/vendor-scalar.sh` (the npm package has no LICENSE file; the MIT text comes from the repo); `/docs` runs under the SPA's CSP (Scalar's default fonts are blocked and fall back to system fonts). SeaweedFS runs as `weed mini -bucket=…` with its identity from `AWS_ACCESS_KEY_ID/SECRET` (no config file); `docker-compose.s3.yml` requires them (`${VAR:?}`). Ambient cloud credentials use the platforms' standard `AWS_*`/`GOOGLE_*`/`AZURE_*` variables (read by obstore) — the one exception to D-002; everything DocExtract reads is `DOCEXTRACT_*`. The Valkey limiter fails open (logged). Built-ins live in `templates/builtin/<key>.json`; the built-in with `is_default` is the platform default template. Validation: `passed` is false when any check fails or a required field is null; rules with null inputs are `skipped` (passed); null `add_equals` operands count as 0; format problems are checks with rule `format`; an approval with corrected data is stored even when rules fail (the human decides). `extractions.template_key` = the requested key or `auto` (classification updates it in M4); the test-key cap counts `created_at` under a per-org advisory lock. Idempotency compares the file SHA-256; an expired key is freed inside the insert transaction; a SECURITY DEFINER function purges expired keys. Findings: JSONB does not keep object key order; SQLAlchemy 2.1 wants `postgresql.distinct_on`; obstore raises the builtin `FileNotFoundError`; python-multipart can parse several parts per chunk, so part headers are snapshotted per event; `strip-ee.sh` uses `sed -i.bak` (BSD sed). FastAPI's default 422 responses are stripped from the public spec (D-019). |
| D-028 | M4 (approved 2026-09-29): **Anthropic structured output is strict only when the schema fits** Anthropic's limits (≤ 16 union-typed, ≤ 24 optional parameters per request); larger templates (the built-in invoice has 21 nullable fields) use a forced tool call validated by the router like JSON-mode output; **prometheus-client** (Apache-2.0 + BSD-2) serves `/metrics` on a separate `DOCEXTRACT_METRICS_PORT` listener in every role, OpenTelemetry SDK traces go out over OTLP/HTTP only when the standard `OTEL_EXPORTER_OTLP_ENDPOINT` is set (standard `OTEL_*` names, like `AWS_*` in D-027); D-015's "FakeProvider auto-route only in self-host" = with no configured `extract` provider a self-host instance routes `classify`/`extract` to the Fake provider (canned answers for known documents, else all-null → review), doctor warns, cloud refuses to start. |
| D-029 | M4 build notes. Model IDs and prices from the providers' docs on 2026-09-29: cheap `gpt-6-luna` / `claude-haiku-4-5` / `gemini-3.5-flash-lite`, mid `gpt-6-sol` / `claude-sonnet-5-5` / `gemini-3.8-flash` (Haiku 4.5 retires not before 2026-10-15; Gemini 3.8 Flash price rises 2027-01-01); none certified. `reasoning` gains `none` (GPT-6 has no `minimal`). The SDKs are majors newer than the spec's era: `openai` 3.x and `anthropic` 1.x run on `httpx2` (mock with `httpx2.MockTransport`); Anthropic's tool input is read from the raw body with `jsonutil.loads` so money keeps its digits; google-genai needs AFC disabled. Interpretations: `usage_daily` / `field_corrections` are written by the pipeline now (C.1 step 12; dashboards in M9) and approvals count corrected fields; an empty `classify` route → default template, empty `escalate` route → no escalation; classification below 0.6 → org `classify_fallback` (`default_template` default, or `not_a_document`); escalation keeps the answer with fewer `error` failures (tie → escalated); `review_mode=always` adds reason `review_always`; unavailability backoff = time since `unavailable_since`, clamped 30 s…15 min, give up after 24 h; per-org slots default 10 (`DOCEXTRACT_PIPELINE_ORG_CONCURRENCY`); run deadline 10 min (< 15-min stale claim); a duplicate job finding a fresh claim re-checks at claim + 15 min; stalled jobs (no worker heartbeat for 60 s) are retried by the scheduler every minute; the breaker's error-rate trigger needs ≥ 10 calls in the 60-s window; Procrastinate `max_attempts=2` (3 runs); the orphan sweep walks `org_*/ext_*/` folders (`BlobStore.list_folders`), dates them by their UUIDv7 and asks `live_extraction_ids()` (SECURITY DEFINER); failed runs record `rendered_pages`; Retry-After 30 while waiting for providers. Findings: SeaweedFS keeps empty "directories" listed after deletes; Tesseract OSD's `rotate` is corrected with `image.rotate(-rotate)`; `docextract eval` runs with placeholder DB settings when none are configured. |
| D-030 | Evaluation data (approved 2026-09-30): the benchmark is shared through git — `eval/benchmark/` holds fictional or openly licensed cases (origin, licence, `sha256`, `expected_validation` in `source.json`, enforced by `scripts/verify_eval_dataset.py` in the test suite); `eval/golden/` stays gitignored for real and unverified-licence documents because the repository is public; the 50 SROIE receipts (a mirror's CC-BY-4.0 label, original licence unverified) are fetched locally by `scripts/fetch_eval_receipts.sh`, never committed. Labels contain only what is printed (`null` otherwise; a `$` sign is not a currency). Codex's first dataset was corrected before committing: its PDFs printed no buyer/address/tax id/currency that `expected.json` claimed, the handwritten total ran off the page, and the AI-generated photo was labelled all-null. reportlab (BSD) regenerates the PDFs via `uv run --with`, not as a dependency. `docextract eval` defaults to local `eval/golden/`, then `eval/benchmark/`; `fake:` models use `eval/seed/`. |
| D-031 | M5 (approved 2026-09-30): **`DOCEXTRACT_WEBHOOK_ALLOW_PRIVATE_NETWORKS`** (default false; cloud refuses it) lets self-hosters deliver to private / loopback addresses and plain `http://` — cloud-metadata and link-local addresses stay blocked; an upload's **`webhook_url` replaces the default endpoint** for that extraction (same secret, same event subscription; other endpoints still notified); **auto-disable counts failed deliveries** (all retries exhausted), not attempts — 50 in a row, any success resets; **secret rotation keeps the previous secret signing for 24 h** (`v1=<new>,v1=<old>`). |
| D-032 | M5 build notes. Signature: HMAC-SHA256 keyed with the whole `whsec_` secret string over `<ts>.<raw body>`, several signatures comma-separated; extra headers `X-DocExtract-Event`, `X-DocExtract-Delivery` (`whd_`), payload `id` (`evt_`) shared by retries and resends (at-least-once; receivers deduplicate). Retries are new jobs scheduled +1 m, +5 m, +30 m, +2 h, +6 h (6 attempts; `next_attempt_at` visible); Procrastinate retries only infrastructure errors. Test event type `webhook.test` (sent even to disabled or unsubscribed endpoints, never counted). A deleted or disabled endpoint cancels its pending deliveries when they come up. The first endpoint becomes the default; ≤ 20 endpoints per org; the delivery log keeps 30 days (SECURITY DEFINER purge, finished deliveries only); the payload is rendered in documented key order (JSONB reorders keys). SSRF: every resolved address must pass (a mixed answer is refused); IPv4 embedded in IPv6 (mapped, 6to4, Teredo, NAT64) is judged as IPv4; the sender connects to the checked IP with `sni_hostname` + `Host` for the name, no keep-alive (a pooled connection is keyed by IP), `trust_env=False`, 10 s timeout, first 1 KB of the response kept. Reference receivers in Python and Node (vitest) share a fixed test vector. |
| D-033 | M6 (approved 2026-09-30): **XlsxWriter** (BSD-2-Clause, pure Python) writes XLSX exports, CSV uses the stdlib; **re-run in place** — the same extraction is processed again as a new *run* (`extractions.run`; results carry `run`; the current run's results are the extraction's result, earlier runs and their corrections stay in the history), with a new page reservation, status back to `queued`, approval cleared and webhooks firing again; re-run options are template / version / **LLM route** (`extract`, or `escalate` run directly as the primary route — then no second escalation); **retention** is 30 days by default everywhere, 1–3,650 days, and self-hosted organizations may keep documents forever (`settings.retention_days: null`; cloud caps by plan in M8). |
| D-034 | M6 build notes. Internal wire format: `number`/`money`/`integer` values in `data` and every other Decimal (validation, metadata, classification, template definitions via Pydantic JSON mode) are decimal strings; strings or numbers are accepted back, exponents are left for `conform` to reject. The SPA gets page/original URLs from `GET …/files` (signed, 5 min) because `<img>` can't send the org header. A dashboard *save* stores a `corrected` result (`created_by`, audited `extraction.corrected` with the changed fields) without approving; any approval counts the current run's corrected fields against the machine result (also `/v1` approvals after a dashboard save). Billing across runs: `billed_pages` accumulates (re-run adds the reservation, finish settles `+= pages − reserved`, failure releases the run's pages); the per-document cost cap applies per run (`run_llm_cost_usd`); `usage_daily` counts every finished run; M8's ledger must key reservations per run. Search: `extractions.search_text` (file name + scalar values outside arrays, lower-cased, ≤ 2,000 chars) with ILIKE inside the org (no trigram index yet); an `ext_…` id matches exactly. Export: ≤ 10,000 matches (≤ 1,000 selected ids), newest first, keyset batches of 200, CSV streamed with a BOM and a formula-injection guard, XLSX through a constant-memory temp file, columns = union of the templates' fields, audited `extractions.exported`. Retention: SECURITY DEFINER `retention_due_extractions()` (ids only) + one tenant transaction per extraction, hourly at :23, ≤ 2,000 per run; files are detached (`storage_key` NULL) before deletion and `purged_at` set after, so a storage failure is retried; queued/processing documents are skipped; results' `data`/`validation` nulled, file name and metadata kept; `purged_at` joins the public extraction (additive). Overview: period counts from `usage_daily`, a zero-filled 30-day UTC trend, review-queue / in-progress from indexed status counts; p50/p95 processing time moves to M9 (percentiles need their own rollup). `/api/internal/meta` gains `llm: {fake, escalate}` (no keys or models). Dashboard uploads are live, `source=dashboard`, attributed to the member and counted in the org's upload rate-limit bucket. UI: Radix Dialog/Tabs, native selects, dark mode from `prefers-color-scheme`, document filters in the URL, review queue = `needs_review` oldest first (J/K/Enter), review screen A/E/J/K and Esc to leave a field. E2E: `scripts/e2e-server.sh` (fresh `docextract_e2e` database on the test Postgres, demo seed, `docextract all` with the built SPA and the Fake provider) started by Playwright; CI job `e2e`. |
| D-035 | M7 (approved 2026-10-01): **google-re2** (BSD-3-Clause, linear-time) compiles and runs every template `regex` rule — RE2 syntax only (no backreferences or lookarounds), checked when a definition is parsed (ReDoS protection, from M3); **test on sample** runs the builder's unsaved draft on a document already in the organization as a background job through the same engine, shows the result only in the builder (kept 24 h), never changes the document or fires webhooks, and is charged like a re-run (released on failure); **auto-classify**: templates gain an optional versioned `description` (≤ 300 chars, an additive Appendix B.1 field) that the classifier reads instead of the extraction instructions, and processing settings gain `classify_templates` (the keys auto-classification may pick; null = every published template). |
| D-036 | M7 build notes. Drafts: at most one per template (partial unique index), numbered one above the highest version, always a valid definition compiled on save, saved whole with the `revision` the editor started from (`save` / `publish` / `discard` with a stale revision → 409 `draft_conflict`); a never-published template can't discard its draft (archive it). The builder API is `/api/internal/org/templates` (`templates:read` / `templates:manage`; `/api/internal/templates` stays the pickers' read-only list); invalid definitions are 400 `invalid_template` with `problems: [{path, message}]` (`fields[2].values`, `rules[0].target`, `""` for cross-field checks, key/path pattern errors in plain words); JSON floats are read as the Decimals they spell. Keys `auto` and `none` (the classifier's no-match answer) are reserved; ≤ 200 templates per org. An org template replaces a built-in key only once it has a published version (`find_template`); archiving the default template is refused unless a built-in has its key. Test runs: `template_tests` rows (definition snapshot, result, pages, `billed_pages`, cost), task `templates.run_test` on the `extract` queue sharing the org's pipeline slots, no waiting for providers (outage → `provider_unavailable` at once), rate-limited with the org's upload bucket, LLM calls recorded with `llm_calls.template_test_id` (left out of the document's activity), credits reserved / committed / released against the sample's extraction id (**the M8 ledger must reference the `tst_` run**), `pages_used` adds the tests' billed pages, `usage_daily` counts their pages and cost but no document; data nulled after 24 h (hourly at :31, SECURITY DEFINER) or at once when the sample is deleted / purged, runs unfinished after 2 h failed uncharged. `required_if.if_equals` compares numerically on numeric fields even when written as a string (decimals round-trip through the builder as strings). Built-ins: `credit_note`, `receipt` (arithmetic rules are warnings: receipt prices often include tax), `purchase_order`; adding descriptions made `invoice` v2. The Fake provider fits canned answers to the requested schema. Frontend: the builder edits a normalized `Definition` (the generated type has optional `rules` / `review_policy`), keeps the server state it started from and adopts newer server state only when nothing is unsaved, checks the definition through `POST …/compile` 400 ms after typing stops, and guards unsaved edits with TanStack Router's `useBlocker`. `scripts/smoke-compose.sh` runs as its own Compose project (`docextract-smoke`) so its `down -v` can't remove the dev stack's volumes. |
| D-037 | M8 (approved 2026-10-02): **BYO storage on Scale and Enterprise** (closes D-021's Q32; flag only, the feature is M10); **Paddle checkout on a separate page** (`/billing/checkout`, ee/, Paddle.js under its own CSP; the SPA's CSP unchanged); **annual billing now, included pages granted monthly** (MRR counts annual ÷ 12); **upgrades apply at once** (Paddle `prorated_immediately`, extra included pages for the rest of the period granted prorated) and **downgrades / cancellations at the next renewal** (`full_next_billing_period`, nothing refunded, the current plan stays until then); **`DOCEXTRACT_BILLING_PROVIDER=fake`** (dev / E2E, cloud refuses it) completes purchases on a local page through the same event path as Paddle's webhooks. |
| D-038 | M8 build notes. Billing is on when `BILLING_PROVIDER` ≠ `none` (any deployment mode; `paddle` requires cloud and its keys). Plans: `billing/plans.yaml` (`tier` orders them; `self_serve: false` for Free and Enterprise; Paddle price ids interpolated from `DOCEXTRACT_PADDLE_PRICE_*` at migrate) upserted into `plans` (app role read-only); `organizations.plan_id` is the plan in force (NULL = Free) and `plan_overrides` the operator's Enterprise terms (`limits` merged, null = unlimited; `features` replace; `included_pages`; `monthly_price_usd`). Enforcement: `403 feature_not_in_plan` / `403 plan_limit_reached` (internal `plan_limit_reached` carries `limit_name`, `limit`, `used`); members = memberships + pending invitations (checked again at accept); custom templates = non-archived org templates (create / duplicate / restore); webhooks gate creating / re-enabling endpoints and `webhook_url` (existing endpoints keep delivering); `auto_classify` gates explicit `auto` (an `auto` default kept from a bigger plan falls back to the built-in default); retention = min(chosen, plan cap), `null` refused with billing; concurrency from the plan; `priority_queue` → Procrastinate priority 10; plan rate limits (`requests_per_min` / `uploads_per_min`) through a 30-s entitlements cache; one Free organization per owner; 10 sign-ups per IP per day. Ledger: lots (`grant` / `topup` / `adjust` > 0) with children pointing at them; reserve from the soonest-expiring usable lot under `org_credit_locks` `FOR UPDATE`; commit = 0 pages or the difference; release returns per lot; a lot with an `expire` row is closed; plan grants carry `sub:<id>:<period start>` / `plan:<key>:<start>` references (unique per org) and expire one day after their period (renewal-webhook grace); a new period's grant expires the earlier plan grants; top-ups 12 months; upgrade grants `upgrade:<sub>:<period>:<plan>` (once per period and plan). Reservations are keyed per extraction run (`extraction_id`, `run`) or template test (`template_test_id`), so reserve rows are written after the row they point at; deleting a queued/processing document releases its run; abandoned template tests (2 h) are failed by Python (`fail_abandoned`) so their credits are released (the SQL purge no longer fails them). Credit periods: a monthly subscription's billing period; annual subscriptions, Free and operator-set plans get monthly slices (`add_months` keeps the anchor's day, clamped). Subscriptions mirror (`billing/mirror.py`): snapshots older than `provider_updated_at` are ignored; a lower tier without a new period becomes `scheduled_plan_id`; canceled / paused → Free and plan grants expired; `past_due` keeps the plan but grants nothing. Webhooks: `POST /billing/webhooks/<provider>` (no session, signature only, ≤ 1 MB), event row inserted with its effects in one transaction (unique `(provider, provider_event_id)`; a racing duplicate loses on the index), outcomes `processed` / `ignored` / `unmatched` / `duplicate` (metric). Organization lookup: existing subscription (SECURITY DEFINER), else `custom_data.organization_id` (`org_…`), else the customer. Paddle adapter: httpx directly (no SDK), `Paddle-Version: 1`, signature ±5 min with any `h1`, `transaction.completed` without a subscription = a purchase (core decides whether its price is a top-up). Scheduled: credit sweep hourly :07, ledger check 02:15 (reservations unsettled after 25 h: the 24-h provider wait plus margin), reconciliation 03:45. `/v1/usage` with billing: the credit period, ledger consumption in it, included pages, balance (public contract unchanged). E2E: a second Playwright server with the fake provider (`billing.spec.ts`). Deferred: disposable-email blocking (needs a maintained domain list), operator plan overrides / adjustments UI (M9), BYO-LLM discount add-on (M10). |
| D-039 | M9 (approved 2026-10-02): **operator actions on an organization are audited in its own audit log** (its owners and admins see impersonation, credit adjustments, plan changes and re-queues, with the operator's email in `meta`) **and listed in the console's operator log** (every `operator.*` entry; the kill-switch, which concerns no organization, only there). |
| D-040 | M9 build notes. Rollups: `usage_breakdown_daily` (per day × `api_key` / `template` / `source`, key `""` for no API key; template tests are source `template_test`) and `processing_times_daily` (queued → finished histogram, buckets 2 s … 3,600 s, Python `bisect_right` = Postgres `width_bucket`; percentiles are bucket upper bounds, null past an hour), both backfilled at migration 0009 from each extraction's latest run; the hourly backfill (:52) fills (organization, day) pairs with finished documents and no rollup row (SECURITY DEFINER `rollup_gaps`, last 35 days) and never changes existing rows. Quality = `field_corrections` grouped by template key (all versions), field rate = corrected ÷ extracted, worst fields need ≥ 5 extractions. Usage pages are processed pages (failed runs count 0), not billed pages. Operator console: platform admins only (404 otherwise); cross-tenant reads with the admin role (the API process needs `DOCEXTRACT_ADMIN_DATABASE_URL`, 503 without); MRR = monthly price, annual ÷ 12, operator-set plans at `monthly_price_usd`; churn = canceled 30 d ÷ (active + canceled); "trial → paid" = Free organizations created in 30 days that subscribed (no trials exist); margin flags cost > 50 % of revenue or cost without revenue; spend spike = today > 2 × the previous 7 days' average; jobs/min from `procrastinate_events`. Tools: impersonation = `sessions.impersonated_org_id` for 1 h (a read-only `OrgContext` with owner permissions; unsafe methods → 403 `read_only`; banner + stop); credit adjustments = ledger `adjust` (billing only); plan override sets `plan_id` + `plan_overrides` (validated) and grants the new period; re-queue = `actions.rerun` with the same template version and route (charged like a re-run; one org's last 7 days, or every org's by failure code in 24 h, ≤ 200); kill-switch = `provider_health.forced_open` (breakers skip it, synced within 5 s; never written by the breakers). Indexes for cross-tenant windows: `llm_calls(created_at)`, failed `extractions(completed_at)`, `webhook_deliveries(created_at)`. A platform admin without an organization lands on `/admin`. E2E: the default server seeds `ops@example.com`; `operator.spec.ts`. |
| D-041 | M10 (approved 2026-10-02): **SAML with signxml** (Apache-2.0, pure Python on lxml + cryptography) and a narrow service provider of our own (SP-initiated, Redirect-binding request, POST-binding response, signed assertion required) instead of python3-saml / pysaml2 (xmlsec C bindings, libxml2 mismatches); **SAML and SCIM act only on verified domains** — owners prove a domain with a DNS TXT record (**dnspython**, ISC) or a platform admin verifies it by hand — so one organization's identity provider can never sign in as, or create, someone at another company; **licence: warn, then grace** — seats (users with a membership) and expiry only warn, 14 days after expiry the ee features switch off, core keeps working; **audit-log export, custom roles and the BYO-LLM add-on are built in M10** (closes D-021's Q33 and D-038's deferral). |
| D-042 | M10 build notes. **Editions**: `docextract.edition` (published by `load_plugins`; `publish_edition=False` for lookups) — ee installed: cloud = every ee feature, self-hosted = the licence's features while valid or in its 14-day grace; `Entitlements.has/require` need the edition *and* the plan; ee routers always registered and gated per request. **Licence**: `dxl1.<b64url JSON>.<b64url Ed25519 sig over "dxl1.<payload>">` (`kid`, `lid`, `licensee`, `seats`, `features`, `iat`, `exp`), trusted keys compiled into `ee/licensing/keys.py` (production `0b5650bf6ff0e14f`, private key with the maintainer, never in the repo); warnings from 30 days before expiry and above the seat count (users with a membership, SECURITY DEFINER count) in doctor, the console and the startup log. **Migrations**: plugin branches have no `depends_on` (Alembic folds a dependency's row into the dependent's, so core's revision would vanish with the plugin); `migrate` upgrades core's head then `heads` under `pg_advisory_xact_lock`, sets aside revisions of removed plugins; `migrate --check` reads them with the app role. **Custom roles** live in core (`custom_roles`, `memberships`/`invitations` role `custom` + `custom_role_id`, RESTRICT) so access survives a lapsed licence; grant = owner, or `members:manage` and target ⊆ own permissions; owner-only permissions never in a custom role; ≤ 50; CRUD in ee. **2FA requirement**: `settings.security.require_two_factor`; `GET /org` and leaving still work. **BYO storage**: `storage_configs.organization_id` is NOT NULL (the platform store stays in the environment — the §7 NULL row is not used); options one envelope-encrypted JSON; another URL retires the previous config, the same URL updates credentials in place; `StoreResolver` caches per (id, verified_at); BYO links stream through `/files/byo/<token>` (Signer `files-byo`, five minutes, content type and disposition signed) so buckets stay private and the CSP is unchanged; option allow-list (no file paths, credential endpoints, ambient-credential switches); custom endpoints pass the webhook SSRF guard at save and at open (obstore resolves DNS itself: rebinding residual, documented); cloud needs explicit credentials and public https; retention skips an organization whose bucket fails; the orphan sweep stays on the platform store. **BYO LLM**: keys per provider type (openai / anthropic / gemini; `base_url` OpenAI only), tested with `ping` on a model of the declared routes; `LLMConfig.declared` keeps entries the platform has no key for; `Router.for_org(OrgKeys)` = the organization's entries with its key + the platform's unless keys-only; BYO calls skip breakers (the kill-switch still applies) and auth-error alerts; keys-only with no covering key → `provider_unavailable` at once; keys savable on any plan, used only with `byo_llm`. **Add-on**: `plans.yaml addons.byo_llm` (40 %), `SubscriptionSnapshot.addons` → `subscriptions.addons` → `byo_llm` + forced keys-only; needs an active self-serve subscription and one key; Paddle = a subscription discount from the next period (`DOCEXTRACT_PADDLE_DISCOUNT_BYO_LLM`) and `discount_id` on top-ups; MRR net of it. **Domains**: TXT `docextract-verification=<token>` on the domain (dnspython, 5 s), one organization per verified domain, manual verification by platform admins (`operator.domain_verified`). **SAML**: one IdP per organization (`sso_settings`), SP URLs keyed by the org's public id (`/saml/<org>/metadata|login|acs`), unsigned Redirect-binding request, `__Host-dx_saml` cookie (SameSite=None, ten minutes) binding the response to the browser, signxml at `./` or `./saml:Assertion/` with exactly one assertion and only the signed element read, no SHA-1 / encrypted / IdP-initiated, replay ids per organization; `user_identities.provider = saml:<org id>`; existing accounts linked by email on verified domains; enforcement through login guards with owners as break-glass; TOTP still asked. **SCIM**: `dxscim_` tokens (≤ 5, prefix lookup), `scim_users` keep `user_name` / `display_name` (users' RLS hides non-members from the org), role = highest mapped built-in group role, else first custom, else the SSO default; owners never changed, last owner 409; `userName` immutable; 600/min. **Audit export**: ≤ 366 days, keyset batches of 1,000. **Packaging**: Caddy 2.11.4 profile (no ACME email: an empty `email` breaks the Caddyfile); Helm migrates in the API init container (a post-install hook deadlocks `helm install --wait`), workers and scheduler wait on `migrate --check`; KEDA counts waiting + running `procrastinate_jobs`; image `ghcr.io/drex7001/docextract` (published in M11); CI jobs `helm` (helm 3.19 lint, kubeconform 0.8 with the CRDs catalog, kind install) and `caddy`; Grafana dashboard checked against the registry; Playwright SSO on an Enterprise E2E server (throwaway licence trusted by `scripts/e2e-enterprise.py` only) with a Python test IdP on another origin. Findings: inclusive C14N breaks an assertion signed on its own then embedded (IdPs use exclusive C14N); obstore constructors read `AWS_*` from the environment; Helm 4 is current (the v2 chart works with 3 and 4). |
| D-043 | M11 (approved 2026-10-02): **AWS KMS in core** — optional `DOCEXTRACT_KMS_KEY_ARN`: each secret's data key is generated and wrapped by KMS (botocore, Apache-2.0) with a brief in-memory cache of unwrapped keys; `rotate-keys` moves values wrapped by the local master key onto KMS; available to self-hosters on AWS too (closes D-021's Q36); **RLS admin-role policies instead of BYPASSRLS** — the RDS master user is NOSUPERUSER without Bypass RLS and PostgreSQL only lets a superuser / BYPASSRLS role grant it, so every RLS table gets a permissive policy for the admin role (the role running migrations) and the admin role is created without BYPASSRLS everywhere (closes D-020's managed-Postgres risk); **Terraform validated offline** (fmt, validate, `terraform test` with mocked providers, tflint, Trivy) — no AWS account used; **CloudFront fronts the whole app and carries the WAF** (§3.3 put the rate rules on the ALB, which behind CloudFront only sees CloudFront's addresses); the ALB accepts CloudFront only and `FORWARDED_ALLOW_IPS` trusts the CloudFront + VPC ranges so per-IP limits see real clients. |
| D-044 | M11 build notes. **RLS**: `admin_access` policies `TO CURRENT_USER` (the migrating role) from the RLS helpers, migration 0011 adds them to existing tables (`ENSURE_ADMIN_POLICIES_SQL`, idempotent); `01-roles.sh` creates the admin role NOBYPASSRLS; doctor `rls.admin_role`, and the app role is refused when it is a member of a table owner; logical dumps / restores as the admin role need `--enable-row-security`. **bootstrap-db**: master user from `DOCEXTRACT_BOOTSTRAP_USER` / `_PASSWORD`, roles, passwords and database from the two URLs; PostgreSQL 16 makes a CREATEROLE creator an administrator without SET, so it grants itself `SET TRUE, INHERIT FALSE` before owning the database; existing roles only get their password back (CREATEROLE can't remove BYPASSRLS); `REVOKE CREATE ON SCHEMA public FROM PUBLIC` as the owner. **Database TLS**: asyncpg refused `sslmode` and psycopg `ssl`, so no URL worked for both; `db/tls.py` gives both libpq's meaning (`require` checks the chain when a root certificate is given), the inline PEM becomes a 0600 temp file for libpq; a TLS-only test PostgreSQL with generated, gitignored certificates. **KMS**: blob v2 = `0x02 | kid (sha256 of the key ARN) | length | KMS ciphertext | nonce | ciphertext`, KMS encryption context `{"docextract:context": <row context>}`, data AAD unchanged (`0x01|context`) so rewraps never touch values; unwrapped keys cached per (wrapped key, context) five minutes, 1,024 entries; key ARNs only (an alias could point elsewhere later); `ReEncrypt` between KMS keys; `EncryptedColumn.context_prefix` (TOTP's is `users.totp_secret`); the master key is optional with KMS (a field validator, so it is reported with other missing settings). **Review findings** F1–F11: `docs-site/ops/security-review.md`. **Disposable emails**: the CC0 list at commit `0c4fd3aa` (9,199 domains, subdomains matched), `/register` only, with billing, `400 disposable_email`. **Status**: `/api/internal/status` cached 10 s; degraded = every platform `extract` entry open and not due for a probe, or kill-switched. **EMF**: `WorkerJobs` (no dimension) and per-`Queue` `Waiting` / `Running` printed by the heartbeat (CloudWatch extracts EMF without a header since 2023). **Alerts**: 13 rules (`page` / `ticket`), promtool unit tests, the chart's copy checked by `test_ops_docs.py`. **Load test**: mock OpenAI-compatible providers answering in 1–2.5 s, the outage triggered by the primary's own call count, upload limits raised; locally 100/100 finished in 16 s. **Backup drill**: pg tools from the pinned postgres:16 image (`--network host` on Linux, `host.docker.internal` on macOS). **Terraform**: module + `examples/production`, aws ≥ 6.60 < 7, random, http (the RDS regional CA bundle); Fargate ARM64; the API task migrates in an init container, workers and scheduler wait on `migrate --check`; worker scaling `IF(tasks > 0, jobs / tasks, jobs)` over `WorkerJobs` and Container Insights' RunningTaskCount; CloudFront forwards `Host` so it can verify the ALB's certificate for the app's name (assets: a Host-only origin request policy); `X-Origin-Verify` secret header; `FORWARDED_ALLOW_IPS` = VPC CIDR + CloudFront ranges (uvicorn resolves right to left, CIDRs allowed); DKIM tokens through the `aws_sesv2_email_identity` data source (mock providers can't fill nested blocks); `terraform test` with ARN-shaped mocks (the provider validates them); Trivy IaC findings accepted inline with reasons. **Release**: push by digest → Trivy per platform → cosign keyless → syft SPDX attested → `imagetools` tags; chart to `oci://ghcr.io/<owner>/charts`, signed; the release drafted from the changelog and published last; `release_version.py` checks six version fields; the SPA stage builds on `$BUILDPLATFORM`; rehearsed against a local registry (cosign 3 needs `--use-signing-config=false` to sign with a key without Rekor). **Tool pins** (3-day cooldown): Trivy 0.74.0, syft 1.52.0, cosign 3.1.3, Terraform 1.16.4, tflint 0.64.0 + AWS ruleset 0.49.0, promtool 3.15.0, actionlint 1.7.12. **Nightly eval**: each provider's cheap model on `eval/benchmark/`, skipped without its key secret, `EVAL_FAIL_UNDER` 0.8, issue `eval-regression`. Findings: Trivy can't parse a multi-member uv workspace lock (pip-audit covers it, the image scan reads installed distributions); RDS PostgreSQL 15+ forces TLS by default; Docker Desktop's `--network host` doesn't publish to the macOS host (`smoke-image.sh`'s last step is Linux-only). |
| D-045 | Public front page (approved 2026-10-03, after M11; ARCHITECTURE.md has no marketing page): `/` is public — signed-out visitors get the landing page (`frontend/src/components/landing/`), signed-in users are redirected to their organization as before (the old `_authed/index.tsx` logic lives in `routes/index.tsx`). It uses the app's own theme: neutral shadcn tokens, the system font stack, `font-semibold tracking-tight` headings, status colours from `StatusBadge`; a printed document stays white paper in both themes. Copy is plain language for business readers (no event names, HTTP or raw validation JSON); JSON appears only as the product's output. Calls to action follow `meta.billing.enabled` ("Start free" vs "Create an account"), no plan numbers hard-coded. The playground's checks (`lib/invoice-checks.ts`) mirror the built-in invoice template's rules with BigInt decimals and the 0.02 tolerance. Sign-up pages show "Account · Confirm email · Organization" (`SignupSteps`). |

# Dependency licences

Every **direct** dependency is listed here with its licence, checked before it was added
(CLAUDE.md → "Before adding a dependency"). `scripts/check_licences.py` fails CI when a direct
dependency in `backend/pyproject.toml`, the root `pyproject.toml` or `frontend/package.json` is
missing from these tables.

Rules: the core is AGPL-3.0 and `ee/` is under a commercial licence, so every dependency must allow
both. **Forbidden:** PyMuPDF/fitz (AGPL), LiteLLM or any LLM meta-router, pillow-heif (its wheels
bundle GPL-2.0 x265; we use pi-heif, D-012), MinIO in the default Compose files.

## Python — runtime (`backend/pyproject.toml`)

| Package | Licence | Why |
|---|---|---|
| `fastapi` | MIT | HTTP API framework |
| `uvicorn` | BSD-3-Clause | ASGI server |
| `pydantic` | MIT | Validation, models |
| `pydantic-settings` | MIT | `DOCEXTRACT_*` settings |
| `sqlalchemy` | MIT | ORM / SQL toolkit (async) |
| `asyncpg` | Apache-2.0 | PostgreSQL driver for the app |
| `alembic` | MIT | Migrations |
| `procrastinate` | MIT | PostgreSQL job queue + scheduler |
| `psycopg` (with `psycopg-binary`, `psycopg-pool`) | LGPL-3.0-only | Procrastinate's connector (D-005); used unmodified as a library. The binary wheel bundles libpq (PostgreSQL licence) |
| `structlog` | MIT OR Apache-2.0 | Structured JSON logs |
| `orjson` | (Apache-2.0 OR MIT) AND MPL-2.0 | Fast JSON with verbatim Decimals (`orjson.Fragment`); MPL-2.0 parts are file-level copyleft, used unmodified |
| `click` | BSD-3-Clause | `docextract` CLI (already a uvicorn dependency) |
| `argon2-cffi` | MIT | argon2id password hashing (D-009) |
| `pyotp` | MIT | TOTP 2FA (D-009) |
| `authlib` | BSD-3-Clause | OIDC client: authorization URL + PKCE, code exchange, ID-token claim validation |
| `joserfc` | BSD-3-Clause | JWS/JWT verification of OIDC ID tokens (Authlib's own JOSE backend) |
| `cryptography` | Apache-2.0 OR BSD-3-Clause | AES-256-GCM envelope encryption, HKDF (D-009) |
| `httpx` | BSD-3-Clause | Outbound HTTP (OIDC discovery/token/JWKS; webhooks in M5) and the ASGI test client |
| `obstore` | MIT | `BlobStore` backends for S3-compatible, GCS and Azure object storage (streaming multipart puts, presigned URLs) |
| `pypdfium2` | Apache-2.0 OR BSD-3-Clause (PDFium: BSD-3-Clause + Apache-2.0; bundled libraries permissive) | PDF page counting at upload; rendering in M4. Replaces PyMuPDF (AGPL, forbidden) |
| `python-multipart` | Apache-2.0 | Streaming multipart parser for uploads (push parser; D-026 — `streaming-form-data` has no Linux arm64 wheels) |
| `redis` | MIT | Client for the optional Valkey rate-limit backend (`RATE_LIMIT_BACKEND=valkey`, D-026) |
| `xlsxwriter` | BSD-2-Clause | XLSX export of the documents page (write-only, constant-memory mode, no dependencies; D-033) |
| `botocore` | Apache-2.0 (adds `jmespath`, MIT) | AWS KMS client for envelope encryption (`DOCEXTRACT_KMS_KEY_ARN`, D-043): the platform AWS credential chain (ECS task role, IRSA, instance profile) without reimplementing SigV4 |
| `google-re2` | BSD-3-Clause (RE2 and its Python binding; prebuilt wheels, no dependencies) | Linear-time regular expressions for template `regex` rules — no catastrophic backtracking on client-written patterns (D-035) |
| `pillow` | MIT-CMU (HPND) | Image decoding, EXIF transpose, resizing, JPEG page images (M4) |
| `pi-heif` | BSD-3-Clause binding; bundled libheif + libde265 are LGPL-3.0, used unmodified as dynamic libraries | HEIC decoding (decode-only, no GPL x265 — D-012) |
| `pytesseract` | Apache-2.0 | Calls the Tesseract binary for orientation detection (OSD) |
| `pyyaml` | MIT | `llm.yaml` / `pricing.yaml` (D-009) |
| `openai` | Apache-2.0 | Official SDK: OpenAI adapter and OpenAI-compatible servers (§10.1) |
| `anthropic` | MIT | Official SDK: Anthropic adapter |
| `google-genai` | Apache-2.0 | Official SDK: Gemini adapter |
| `prometheus-client` | Apache-2.0 AND BSD-2-Clause | `/metrics` on its own listener (D-028) |
| `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-exporter-otlp-proto-http` | Apache-2.0 | Traces over OTLP/HTTP when `OTEL_EXPORTER_OTLP_ENDPOINT` is set (D-028) |

Notable transitive dependencies of the M4 SDKs, all permissive: `httpx2` / `httpcore2` (BSD-3-Clause,
the HTTP stack of the `openai` and `anthropic` SDKs), `jiter` (MIT), `distro` (Apache-2.0), `docstring-parser`
(MIT), `google-auth` (Apache-2.0), `requests` (Apache-2.0), `urllib3` (MIT), `charset-normalizer` (MIT),
`tenacity` (Apache-2.0), `websockets` (BSD-3-Clause), `pyasn1` / `pyasn1-modules` (BSD-2-Clause), `protobuf`
(BSD-3-Clause), `googleapis-common-protos` and the other `opentelemetry-*` packages (Apache-2.0), `truststore`
(MIT), `sniffio` (MIT OR Apache-2.0).

## Python — Enterprise plugins (`ee/pyproject.toml`)

| Package | Licence | Why |
|---|---|---|
| `httpx` | BSD-3-Clause | Paddle Billing API client (listed above for core too) |
| `signxml` | Apache-2.0 | XML signature verification of SAML responses (pure Python on lxml + cryptography; D-041) |
| `dnspython` | ISC | DNS TXT lookups for verified email domains (SAML / SCIM, D-041) |

Transitive: `lxml` (BSD-3-Clause; its wheels bundle libxml2 / libxslt, MIT), `certifi` (MPL-2.0, file-level copyleft,
used unmodified — already pulled in by `httpx`).

## Python — development (root `pyproject.toml`, group `dev`)

| Package | Licence | Why |
|---|---|---|
| `pytest` | MIT | Tests |
| `pytest-asyncio` | Apache-2.0 | Async tests |
| `pytest-cov` | MIT | Coverage |
| `ruff` | MIT | Lint + format |
| `mypy` | MIT | Type checking |
| `watchfiles` | MIT | Hot reload in development |

Build/CI tools (not installed into the image): `hatchling` (MIT, build backend),
`pip-audit` (Apache-2.0, run with `uvx` in CI), `uv` (MIT OR Apache-2.0), `oasdiff` (Apache-2.0, public API
breaking-change check in CI, run from its pinned container image).

Committed test and evaluation data: `eval/seed/` (synthetic documents generated by
`scripts/make_seed_fixtures.py`, fictional companies), `eval/benchmark/` (fictional documents: PDFs rendered with
reportlab — BSD, run through `uv run --with reportlab==4.5.1`, not a project dependency — handwritten images drawn
with Pillow and the macOS Bradley Hand font, and one AI-generated photo; provenance per case in `source.json`) and
`backend/tests/fixtures/sample.heic` (a generated image converted with macOS `sips`). `eval/golden/` is never
committed; `scripts/fetch_eval_receipts.sh` (needs `curl` and `jq`) downloads the SROIE receipts there because
their licence for republishing could not be verified.

Vendored assets: the Scalar API reference bundle `@scalar/api-reference` (MIT) is served from
`backend/src/docextract/static/scalar/` for `/docs` (D-014; `scripts/vendor-scalar.sh` updates it). The
disposable-email domain list `backend/src/docextract/auth/disposable_domains.txt` comes from
[disposable-email-domains](https://github.com/disposable-email-domains/disposable-email-domains) (CC0-1.0) at a pinned
commit (`scripts/update_disposable_domains.py` refreshes it).

Services used only in development and tests (never in the default self-host Compose file): SeaweedFS
(Apache-2.0, optional `deploy/docker-compose.s3.yml` profile and the S3 test suite), Valkey (BSD-3-Clause,
rate-limit backend tests), Mailpit (MIT, dev email).

## Frontend — runtime (`frontend/package.json` `dependencies`)

| Package | Licence | Why |
|---|---|---|
| `react`, `react-dom` | MIT | UI |
| `@tanstack/react-router` | MIT | Routing |
| `@tanstack/react-query` | MIT | Server state |
| `openapi-fetch` | MIT | Typed API client runtime |
| `@radix-ui/react-slot`, `@radix-ui/react-label`, `@radix-ui/react-dialog`, `@radix-ui/react-tabs` | MIT | shadcn/ui primitives (dialogs and tabs from M6) |
| `class-variance-authority` | Apache-2.0 | shadcn/ui variants |
| `clsx` | MIT | Class names |
| `tailwind-merge` | MIT | Class conflict resolution |
| `lucide-react` | ISC | Icons |
| `qrcode` | MIT | 2FA enrolment QR code, rendered as SVG in the browser (D-024) |
| `recharts` | MIT | Dashboard charts (overview trend, M6; analytics pages, M9). Pulls in redux-toolkit, immer, d3 modules via victory-vendor — MIT / ISC |

## Frontend — development (`devDependencies`)

| Package | Licence | Why |
|---|---|---|
| `vite` | MIT | Dev server + build |
| `@vitejs/plugin-react` | MIT | React support for Vite |
| `typescript` | Apache-2.0 | Type checking (5.9: typescript-eslint and openapi-typescript do not support TS 7 yet) |
| `@types/react`, `@types/react-dom`, `@types/node`, `@types/qrcode` | MIT | Type definitions |
| `@tanstack/router-plugin` | MIT | File-based route generation |
| `tailwindcss`, `@tailwindcss/vite` | MIT | Styling |
| `tw-animate-css` | MIT | shadcn/ui animations |
| `openapi-typescript` | MIT | Generates `src/api/schema.d.ts` |
| `vitest` | MIT | Unit tests |
| `jsdom` | MIT | DOM for tests |
| `@testing-library/react`, `@testing-library/jest-dom`, `@testing-library/user-event` | MIT | Component tests |
| `eslint`, `@eslint/js`, `typescript-eslint`, `eslint-plugin-react-hooks`, `eslint-plugin-react-refresh`, `globals` | MIT | Linting |
| `prettier`, `prettier-plugin-tailwindcss` | MIT | Formatting |
| `@playwright/test` | Apache-2.0 | End-to-end browser test (login → upload → review → approve, CI job `e2e`) |

## System components (Docker image, Compose)

| Component | Licence | Where |
|---|---|---|
| Python 3.12 (`python:3.12-slim-bookworm`) | PSF-2.0 | Runtime image base |
| Tesseract OCR + `osd` data (Debian `tesseract-ocr`, `tesseract-ocr-osd`) | Apache-2.0 | Orientation detection of photos (M4); leptonica is BSD-2-Clause |
| Node.js 24 (`node:24-bookworm-slim`) | MIT | Build stage and dev server only; not in the runtime image |
| PostgreSQL 16 (`postgres:16-bookworm`) | PostgreSQL | Database (Compose, CI) |
| Mailpit | MIT | Development email catcher (dev overlay only) |

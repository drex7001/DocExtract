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
`pip-audit` (Apache-2.0, run with `uvx` in CI), `uv` (MIT OR Apache-2.0).

## Frontend — runtime (`frontend/package.json` `dependencies`)

| Package | Licence | Why |
|---|---|---|
| `react`, `react-dom` | MIT | UI |
| `@tanstack/react-router` | MIT | Routing |
| `@tanstack/react-query` | MIT | Server state |
| `openapi-fetch` | MIT | Typed API client runtime |
| `@radix-ui/react-slot`, `@radix-ui/react-label` | MIT | shadcn/ui primitives |
| `class-variance-authority` | Apache-2.0 | shadcn/ui variants |
| `clsx` | MIT | Class names |
| `tailwind-merge` | MIT | Class conflict resolution |
| `lucide-react` | ISC | Icons |
| `qrcode` | MIT | 2FA enrolment QR code, rendered as SVG in the browser (D-024) |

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

## System components (Docker image, Compose)

| Component | Licence | Where |
|---|---|---|
| Python 3.12 (`python:3.12-slim-bookworm`) | PSF-2.0 | Runtime image base |
| Tesseract OCR + `osd` data (Debian `tesseract-ocr`, `tesseract-ocr-osd`) | Apache-2.0 | Orientation detection (M4); leptonica is BSD-2-Clause |
| Node.js 24 (`node:24-bookworm-slim`) | MIT | Build stage and dev server only; not in the runtime image |
| PostgreSQL 16 (`postgres:16-bookworm`) | PostgreSQL | Database (Compose, CI) |
| Mailpit | MIT | Development email catcher (dev overlay only) |

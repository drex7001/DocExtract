#!/usr/bin/env bash
# The server the Playwright end-to-end test drives (frontend/playwright.config.ts starts it): a fresh
# database on the test Postgres, migrated, the demo organization seeded (owner@example.com / password),
# a platform operator (ops@example.com / operator-password), then `docextract all` — API, the built SPA
# (frontend/dist) and the embedded worker — on E2E_PORT.
# No LLM key: documents are answered by the Fake provider's canned seed answers (D-028).
#
# Needs the test Postgres (`make test-db`; CI: its service container) and a built SPA (`npm run build`).
#   DOCEXTRACT_TEST_PG_HOST / _PORT (default 127.0.0.1:55432), E2E_PORT (default 8766), E2E_DB (default
#   docextract_e2e), E2E_BILLING_PROVIDER (e.g. `fake`: plans, credits and the Billing page, D-037),
#   E2E_ENTERPRISE=1 (an Enterprise instance on a throwaway licence: scripts/e2e-enterprise.py, D-041)
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
host="${DOCEXTRACT_TEST_PG_HOST:-127.0.0.1}"
pg_port="${DOCEXTRACT_TEST_PG_PORT:-55432}"
port="${E2E_PORT:-8766}"
db="${E2E_DB:-docextract_e2e}"
storage="$(mktemp -d "${TMPDIR:-/tmp}/docextract-e2e.XXXXXX")"

[ -f frontend/dist/index.html ] || { echo "frontend/dist is missing: run 'npm run build' in frontend/" >&2; exit 1; }

export DOCEXTRACT_DATABASE_URL="postgresql+asyncpg://docextract_app:app@$host:$pg_port/$db"
export DOCEXTRACT_ADMIN_DATABASE_URL="postgresql+asyncpg://docextract_admin:admin@$host:$pg_port/$db"
export DOCEXTRACT_SECRET_KEY="e2e-test-secret-key-0123456789abcdef-0123456789"
export DOCEXTRACT_ENCRYPTION_MASTER_KEY="e2e-test-master-key-0123456789abcdef-0123456789"
export DOCEXTRACT_PUBLIC_BASE_URL="http://localhost:$port"
export DOCEXTRACT_STORAGE_URL="file://$storage"
export DOCEXTRACT_EMAIL_BACKEND="console"
export DOCEXTRACT_LOG_LEVEL="WARNING"
if [ -n "${E2E_BILLING_PROVIDER:-}" ]; then
  export DOCEXTRACT_BILLING_PROVIDER="$E2E_BILLING_PROVIDER"
fi

uv run python - "$host" "$pg_port" "$db" <<'PY'
import asyncio, sys

import asyncpg

host, port, name = sys.argv[1], int(sys.argv[2]), sys.argv[3]

async def main() -> None:
    connection = await asyncpg.connect(f"postgresql://postgres:postgres@{host}:{port}/postgres", timeout=10)
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{name}" OWNER docextract_admin')
        await connection.execute(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC')
        await connection.execute(f'GRANT CONNECT, TEMPORARY ON DATABASE "{name}" TO docextract_app')
    finally:
        await connection.close()

asyncio.run(main())
PY
uv run docextract migrate >/dev/null
uv run docextract create-admin --demo >/dev/null
# A platform operator for the operator console (ops@example.com / operator-password).
echo "operator-password" | uv run docextract create-admin --email ops@example.com --name "Ops" --password-stdin >/dev/null
if [ -n "${E2E_ENTERPRISE:-}" ]; then
  read -r E2E_LICENCE_PUBLIC_KEY DOCEXTRACT_LICENSE_KEY < <(uv run python scripts/e2e-enterprise.py licence)
  export E2E_LICENCE_PUBLIC_KEY DOCEXTRACT_LICENSE_KEY
  exec uv run python scripts/e2e-enterprise.py all --host 127.0.0.1 --port "$port"
fi
exec uv run docextract all --host 127.0.0.1 --port "$port"

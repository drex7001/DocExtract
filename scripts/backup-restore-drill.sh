#!/usr/bin/env bash
# Backup / restore drill on a seeded instance (ARCHITECTURE.md §18; runbook docs-site/ops/backup-restore.md; CI job
# backup-drill). A fresh source database on the test Postgres, migrated; the demo organization; three documents
# processed through the real pipeline (Fake provider) into file storage; a webhook endpoint (an envelope-encrypted
# secret). Then scripts/backup_restore_drill.py backs it up as the admin role (no superuser), restores it into a scratch
# database and directory, serves the copy with `docextract api` and verifies it. Exit 1 when a check fails.
#
# Needs the test Postgres (`make test-db`; CI: its service container) and Docker (pg_dump / pg_restore come from the
# pinned postgres:16 image).
#   DOCEXTRACT_TEST_PG_HOST / _PORT (default 127.0.0.1:55432), DRILL_PORT (18880), DRILL_REPORT (a JSON path)
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
host="${DOCEXTRACT_TEST_PG_HOST:-127.0.0.1}"
pg_port="${DOCEXTRACT_TEST_PG_PORT:-55432}"
port="${DRILL_PORT:-18880}"
source_db="docextract_drill"
work="$(mktemp -d "${TMPDIR:-/tmp}/docextract-drill.XXXXXX")"
mkdir -p "$work/storage" "$work/backup" "$work/restored"

pid=""
cleanup() { [ -n "$pid" ] && kill "$pid" 2>/dev/null; wait 2>/dev/null || true; }
trap cleanup EXIT

export DOCEXTRACT_DATABASE_URL="postgresql+asyncpg://docextract_app:app@$host:$pg_port/$source_db"
export DOCEXTRACT_ADMIN_DATABASE_URL="postgresql+asyncpg://docextract_admin:admin@$host:$pg_port/$source_db"
export DRILL_SUPERUSER_URL="postgresql://postgres:postgres@$host:$pg_port/postgres"
export DOCEXTRACT_SECRET_KEY="drill-secret-key-0123456789abcdef-0123456789abcdef"
export DOCEXTRACT_ENCRYPTION_MASTER_KEY="drill-master-key-0123456789abcdef-0123456789abcdef"
export DOCEXTRACT_PUBLIC_BASE_URL="http://localhost:$port"
export DOCEXTRACT_STORAGE_URL="file://$work/storage"
export DOCEXTRACT_EMAIL_BACKEND="console"
export DOCEXTRACT_LOG_LEVEL="WARNING"
unset DOCEXTRACT_OPENAI_API_KEY DOCEXTRACT_ANTHROPIC_API_KEY DOCEXTRACT_GEMINI_API_KEY  # the Fake provider only

wait_ready() {
  for _ in $(seq 1 60); do curl -sf "http://127.0.0.1:$port/readyz" >/dev/null 2>&1 && return 0; sleep 1; done
  echo "the API did not become ready" >&2; return 1
}

echo "== source: a fresh database, the demo organization, three processed documents, a webhook secret"
uv run python - "$DRILL_SUPERUSER_URL" "$source_db" <<'PY'
import asyncio, sys

import asyncpg

async def main(url: str, name: str) -> None:
    connection = await asyncpg.connect(url, timeout=10)
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{name}" OWNER docextract_admin')
        await connection.execute(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC')
        await connection.execute(f'GRANT CONNECT, TEMPORARY ON DATABASE "{name}" TO docextract_app')
    finally:
        await connection.close()

asyncio.run(main(sys.argv[1], sys.argv[2]))
PY
uv run docextract migrate >/dev/null
key="$(uv run docextract create-admin --demo | sed -n 's/^Live API key (shown once, store it now): //p')"
[ -n "$key" ] || { echo "no demo API key" >&2; exit 1; }

uv run docextract all --host 127.0.0.1 --port "$port" > "$work/source.log" 2>&1 & pid=$!
wait_ready
ids=()
for case in born-digital receipt purchase-order; do
  file="$(ls eval/seed/$case/document.* | head -1)"
  id="$(curl -sf -H "Authorization: Bearer $key" -F "file=@$file" "http://127.0.0.1:$port/v1/extractions" \
    | uv run python -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
  ids+=("$id")
done
for id in "${ids[@]}"; do
  for _ in $(seq 1 90); do
    status="$(curl -sf -H "Authorization: Bearer $key" "http://127.0.0.1:$port/v1/extractions/$id" \
      | uv run python -c 'import json,sys; print(json.load(sys.stdin)["status"])')"
    case "$status" in completed|needs_review|failed) break ;; esac
    sleep 1
  done
  echo "  $id: $status"
done
kill "$pid"; wait "$pid" 2>/dev/null || true; pid=""

uv run python - <<'PY'
import asyncio, secrets

import asyncpg

import docextract.db.models  # noqa: F401 - registers every table for the ORM
from docextract import clock
from docextract.config import get_settings
from docextract.db.engine import app_database
from docextract.db.rls import tenant_session
from docextract.ids import uuid7
from docextract.security.envelope import Keyring
from docextract.webhooks.models import WebhookEndpoint
from docextract.webhooks.service import secret_context

async def main() -> None:
    settings = get_settings()
    admin = await asyncpg.connect(settings.require_admin_database_url().replace("postgresql+asyncpg", "postgresql"))
    org_id = await admin.fetchval("SELECT id FROM organizations WHERE slug = 'demo'")
    await admin.close()
    db = app_database(settings)
    endpoint_id = uuid7()
    async with tenant_session(db, org_id) as session:
        session.add(
            WebhookEndpoint(
                id=endpoint_id,
                organization_id=org_id,
                url="https://hooks.example.com/docextract",
                events=["extraction.completed"],
                secret_enc=Keyring.from_settings(settings).encrypt(
                    ("whsec_" + secrets.token_urlsafe(24)).encode(), context=secret_context(endpoint_id)
                ),
                created_at=clock.utcnow(),
                updated_at=clock.utcnow(),
            )
        )
    await db.dispose()

asyncio.run(main())
PY

echo "== backup (pg_dump as the admin role + storage archive)"
uv run python scripts/backup_restore_drill.py backup --storage-dir "$work/storage" --backup-dir "$work/backup" \
  --scratch-storage "$work/restored"
echo "== restore into a scratch database and directory"
uv run python scripts/backup_restore_drill.py restore --backup-dir "$work/backup" --scratch-storage "$work/restored"

echo "== serve the restored copy and verify it"
restored_db="docextract_restore_drill"
DOCEXTRACT_DATABASE_URL="postgresql+asyncpg://docextract_app:app@$host:$pg_port/$restored_db" \
DOCEXTRACT_ADMIN_DATABASE_URL="postgresql+asyncpg://docextract_admin:admin@$host:$pg_port/$restored_db" \
DOCEXTRACT_STORAGE_URL="file://$work/restored/storage" \
  uv run docextract api --host 127.0.0.1 --port "$port" > "$work/restored.log" 2>&1 & pid=$!
wait_ready
status=0
uv run python scripts/backup_restore_drill.py verify --backup-dir "$work/backup" --scratch-storage "$work/restored" \
  --api "http://127.0.0.1:$port" --api-key "$key" --report "${DRILL_REPORT:-$work/drill.json}" || status=$?
[ "$status" -eq 0 ] || tail -n 30 "$work/source.log" "$work/restored.log" || true
exit "$status"

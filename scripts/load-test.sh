#!/usr/bin/env bash
# Load test with a primary-provider outage (ARCHITECTURE.md §18, §20 M11; docs-site/ops/load-testing.md).
#
# A fresh database on the test Postgres; two mock OpenAI-compatible providers (scripts/loadtest.py mock-llm) routed as
# `extract: [primary, secondary]`; the production process split — one `api`, two `worker`s, one `scheduler`; then
# LOAD_UPLOADS (100) concurrent uploads over LOAD_ORGS (5) organizations. Once a quarter are done the primary starts
# answering 503: every document must still finish on the secondary, the primary's breaker must open, and after the
# provider recovers new documents must use it again. Exit 1 when a check fails; the report goes to LOAD_REPORT_DIR.
#
# Needs the test Postgres (`make test-db`; CI: its service container). No real LLM is called.
#   DOCEXTRACT_TEST_PG_HOST / _PORT (default 127.0.0.1:55432), LOAD_PORT (18780), LOAD_UPLOADS, LOAD_ORGS,
#   LOAD_WORKERS (2), LOAD_WORKER_CONCURRENCY (8), LOAD_REPORT_DIR (default: a temp dir)
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
host="${DOCEXTRACT_TEST_PG_HOST:-127.0.0.1}"
pg_port="${DOCEXTRACT_TEST_PG_PORT:-55432}"
port="${LOAD_PORT:-18780}"
uploads="${LOAD_UPLOADS:-100}"
orgs="${LOAD_ORGS:-5}"
workers="${LOAD_WORKERS:-2}"
concurrency="${LOAD_WORKER_CONCURRENCY:-8}"
db="docextract_load"
primary_port=18701
secondary_port=18702
work="$(mktemp -d "${TMPDIR:-/tmp}/docextract-load.XXXXXX")"
report_dir="${LOAD_REPORT_DIR:-$work}"
mkdir -p "$report_dir" "$work/storage"

pids=()
cleanup() {
  for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup EXIT

export DOCEXTRACT_DATABASE_URL="postgresql+asyncpg://docextract_app:app@$host:$pg_port/$db"
export DOCEXTRACT_ADMIN_DATABASE_URL="postgresql+asyncpg://docextract_admin:admin@$host:$pg_port/$db"
export DOCEXTRACT_SECRET_KEY="load-test-secret-key-0123456789abcdef-0123456789"
export DOCEXTRACT_ENCRYPTION_MASTER_KEY="load-test-master-key-0123456789abcdef-0123456789"
export DOCEXTRACT_PUBLIC_BASE_URL="http://localhost:$port"
export DOCEXTRACT_STORAGE_URL="file://$work/storage"
export DOCEXTRACT_EMAIL_BACKEND="console"
export DOCEXTRACT_LOG_LEVEL="WARNING"
export DOCEXTRACT_LLM_ROUTING_FILE="$work/llm.yaml"
# Platform limits, not tenant limits, are under test: the per-organization upload bucket would stop the burst first.
export DOCEXTRACT_RATE_LIMIT_UPLOADS_PER_MIN=10000
export DOCEXTRACT_RATE_LIMIT_ORG_PER_MIN=100000
export DOCEXTRACT_RATE_LIMIT_POLL_PER_MIN=100000

cat > "$work/llm.yaml" <<YAML
providers:
  primary:
    type: openai_compat
    base_url: http://127.0.0.1:$primary_port/v1
  secondary:
    type: openai_compat
    base_url: http://127.0.0.1:$secondary_port/v1
routes:
  classify:
    - { provider: primary, model: load-primary }
    - { provider: secondary, model: load-secondary }
  extract:
    - { provider: primary, model: load-primary }
    - { provider: secondary, model: load-secondary }
  escalate: []
policy:
  timeout_s: 15
  max_fallback_depth: 2
  per_document_cost_cap_usd: 0.05
  max_output_tokens: 4000
YAML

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
uv run python scripts/loadtest.py seed --orgs "$orgs" > "$work/keys.json"

uv run python scripts/loadtest.py mock-llm --port "$primary_port" & pids+=($!)
uv run python scripts/loadtest.py mock-llm --port "$secondary_port" & pids+=($!)
uv run docextract api --host 127.0.0.1 --port "$port" > "$work/api.log" 2>&1 & pids+=($!)
metrics=()
for index in $(seq 1 "$workers"); do
  metrics_port=$((18790 + index))
  DOCEXTRACT_METRICS_PORT="$metrics_port" DOCEXTRACT_METRICS_HOST=127.0.0.1 \
    uv run docextract worker --concurrency "$concurrency" > "$work/worker-$index.log" 2>&1 & pids+=($!)
  metrics+=("http://127.0.0.1:$metrics_port")
done
uv run docextract scheduler > "$work/scheduler.log" 2>&1 & pids+=($!)

for _ in $(seq 1 60); do
  curl -sf "http://127.0.0.1:$port/readyz" >/dev/null 2>&1 && curl -sf "http://127.0.0.1:$primary_port/_control" >/dev/null 2>&1 \
    && curl -sf "http://127.0.0.1:$secondary_port/_control" >/dev/null 2>&1 && break
  sleep 1
done

status=0
uv run python scripts/loadtest.py run \
  --api "http://127.0.0.1:$port" --keys "$work/keys.json" \
  --primary "http://127.0.0.1:$primary_port" --secondary "http://127.0.0.1:$secondary_port" \
  --metrics "$(IFS=,; echo "${metrics[*]}")" --admin-url "$DOCEXTRACT_ADMIN_DATABASE_URL" \
  --uploads "$uploads" --report "$report_dir/load-test.json" || status=$?
if [ "$status" -ne 0 ]; then
  echo "--- logs ($work) ---"
  tail -n 40 "$work"/api.log "$work"/worker-*.log "$work"/scheduler.log || true
fi
echo "Report: $report_dir/load-test.md"
exit "$status"

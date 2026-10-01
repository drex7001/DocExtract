#!/usr/bin/env bash
# `docker compose up` from a clean clone must work (definition of done). Brings up the dev stack,
# checks the API, the Vite dev server and its proxy, then tears everything down.
set -euo pipefail
cd "$(dirname "$0")/.."
# Its own Compose project: `down -v` at the end must never remove the volumes of your running dev stack
# (`docextract-dev`). Stop that stack first, or set DOCEXTRACT_DEV_*_PORT, when the ports clash.
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-docextract-smoke}"

app_port="${DOCEXTRACT_DEV_APP_PORT:-8000}"
vite_port="${DOCEXTRACT_DEV_VITE_PORT:-5173}"
trap 'docker compose logs --tail 30; docker compose down -v >/dev/null 2>&1 || true' EXIT

docker compose up -d --build --wait --wait-timeout 600
curl -sf "http://127.0.0.1:$app_port/readyz" | grep -q '"database":"ok"'
curl -sf "http://127.0.0.1:$vite_port/" | grep -q '/src/main.tsx'
curl -sf "http://127.0.0.1:$vite_port/api/internal/meta" | grep -q '"name":"DocExtract"'

trap - EXIT
docker compose down -v >/dev/null
echo "compose smoke test passed"

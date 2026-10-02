#!/bin/sh
# Run the core test suite on a copy of the repo with ee/ deleted (mirrors CI job `community`).
set -eu
cd "$(dirname "$0")/.."

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git ls-files -z --cached --others --exclude-standard | tar --null -T - -cf - | tar -xf - -C "$work"
# The TLS-only test PostgreSQL runs with this checkout's generated (gitignored) certificates: the copy must trust them.
cp deploy/postgres/test-tls/*.crt deploy/postgres/test-tls/server.key "$work/deploy/postgres/test-tls/" 2>/dev/null || true
cd "$work"
sh scripts/strip-ee.sh
uv sync --locked --all-packages --quiet
uv run --no-sync python -c "
from importlib.metadata import entry_points
import importlib.util
assert importlib.util.find_spec('docextract_ee') is None, 'docextract_ee is still importable'
assert not list(entry_points(group='docextract.plugins')), 'plugins still registered'
print('community build: no ee package, no plugins')"
uv run --no-sync pytest backend/tests -q

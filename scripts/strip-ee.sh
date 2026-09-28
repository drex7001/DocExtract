#!/bin/sh
# Produce the community build: delete ee/ and drop it from the uv workspace, then re-lock.
# Used by CI (job `community`), `make test-community` and `docker build --build-arg EDITION=community`.
set -eu
cd "$(dirname "$0")/.."

rm -rf ee
sed -i 's/^members = \["backend", "ee"\]$/members = ["backend"]/' pyproject.toml
if ! grep -q '^members = \["backend"\]$' pyproject.toml; then
  echo "strip-ee: could not remove ee from [tool.uv.workspace] members" >&2
  exit 1
fi
uv lock --quiet
echo "strip-ee: ee/ removed; workspace re-locked without docextract-ee"

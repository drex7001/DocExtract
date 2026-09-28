#!/usr/bin/env bash
# Vendor the Scalar API reference bundle served at /docs (D-014): download the pinned npm tarball,
# verify it against the pinned SHA-512 integrity, and copy the standalone bundle + licence into the
# Python package. To upgrade: bump VERSION and INTEGRITY (from `npm view @scalar/api-reference@<v>
# dist.integrity`), run this script, check /docs, commit.
set -euo pipefail

VERSION="1.72.1"
INTEGRITY="sha512-XpEJ0rfc/cXbCrR+iC4kK0o/WwX2dTtGQbT049OlPKAHD6IMIFdTeGz2r+M27P2EDWKyUITRm/NzlP8z2pw/Ow=="
TARBALL_URL="https://registry.npmjs.org/@scalar/api-reference/-/api-reference-${VERSION}.tgz"
# The npm package carries no LICENSE file; the MIT text comes from the repository (same licence).
LICENSE_URL="https://raw.githubusercontent.com/scalar/scalar/main/LICENSE"
DEST="$(cd "$(dirname "$0")/.." && pwd)/backend/src/docextract/static/scalar"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
curl -fsSL "$TARBALL_URL" -o "$work/scalar.tgz"
actual="sha512-$(openssl dgst -sha512 -binary "$work/scalar.tgz" | openssl base64 -A)"
if [ "$actual" != "$INTEGRITY" ]; then
  echo "integrity mismatch for @scalar/api-reference@${VERSION}: got $actual" >&2
  exit 1
fi
tar -xzf "$work/scalar.tgz" -C "$work" package/dist/browser/standalone.js package/package.json
grep -q '"license": *"MIT"' "$work/package/package.json" || { echo "licence is no longer MIT: review before vendoring" >&2; exit 1; }
curl -fsSL "$LICENSE_URL" -o "$work/LICENSE"
grep -q "^MIT License" "$work/LICENSE" || { echo "unexpected licence text at $LICENSE_URL" >&2; exit 1; }
mkdir -p "$DEST"
cp "$work/package/dist/browser/standalone.js" "$DEST/standalone.js"
cp "$work/LICENSE" "$DEST/LICENSE"
printf '@scalar/api-reference %s (MIT)\n%s\n' "$VERSION" "$INTEGRITY" > "$DEST/VERSION"
echo "vendored @scalar/api-reference ${VERSION} into ${DEST#"$PWD"/}"

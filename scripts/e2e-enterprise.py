"""Run `docextract` as an Enterprise instance for the Playwright tests (scripts/e2e-server.sh with E2E_ENTERPRISE=1).

Test harness only: it trusts one more licence-signing key — a throwaway pair generated for the run, its public half in
E2E_LICENCE_PUBLIC_KEY, the licence it signed in DOCEXTRACT_LICENSE_KEY — then hands over to the normal CLI. The
product itself trusts only the keys compiled into `ee/` (docs-site/licensing.md).

    uv run python scripts/e2e-enterprise.py licence      # prints `<public key b64> <licence key>`
    uv run python scripts/e2e-enterprise.py all --host 127.0.0.1 --port 8768
"""

from __future__ import annotations

import base64
import os
import sys
from datetime import UTC, datetime


def licence() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    from docextract_ee.licensing.token import issue

    key = Ed25519PrivateKey.generate()
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    token = issue(key, licence_id="lic_e2e", licensee="E2E", seats=None, issued_at=datetime.now(UTC), expires_at=None)
    print(base64.b64encode(raw).decode(), token)


def run() -> None:
    from docextract_ee.licensing import keys
    from docextract_ee.licensing.token import key_id, public_key_from_b64

    public = os.environ["E2E_LICENCE_PUBLIC_KEY"]
    keys.TRUSTED_PUBLIC_KEYS[key_id(public_key_from_b64(public))] = public

    from docextract.cli import main

    main(sys.argv[1:], prog_name="docextract")


if __name__ == "__main__":
    if sys.argv[1:] == ["licence"]:
        licence()
    else:
        run()

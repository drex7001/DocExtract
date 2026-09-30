"""Webhook signing (ARCHITECTURE.md Appendix A.4).

    X-DocExtract-Timestamp: <unix seconds>
    X-DocExtract-Signature: v1=<hex HMAC-SHA256(secret, timestamp + "." + raw_body)>

The HMAC key is the secret string exactly as shown to the customer (`whsec_…`). During the 24 hours after
a rotation the previous secret signs too: `v1=<new>,v1=<old>` (D-031) — a receiver accepts the request when
any `v1` signature matches its secret. `verify` is the reference receiver implementation used in the docs
and tests; receivers also reject timestamps older than 5 minutes.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

SECRET_PREFIX = "whsec_"  # noqa: S105 - the prefix, not a secret
TOLERANCE_S = 300


def new_secret() -> str:
    return SECRET_PREFIX + base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")


def signature(secret: str, timestamp: int, body: bytes) -> str:
    message = str(timestamp).encode("ascii") + b"." + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def signature_header(secrets_in_use: list[str], timestamp: int, body: bytes) -> str:
    return ",".join(f"v1={signature(secret, timestamp, body)}" for secret in secrets_in_use)


def verify(secret: str, *, timestamp: str, signatures: str, body: bytes, now: int) -> bool:
    """What a receiver does: fresh timestamp, and any `v1` signature equal to our own (constant time)."""
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs(now - sent_at) > TOLERANCE_S:
        return False
    expected = signature(secret, sent_at, body)
    candidates = [part.strip().removeprefix("v1=") for part in signatures.split(",") if part.strip().startswith("v1=")]
    return any(hmac.compare_digest(expected, candidate) for candidate in candidates)

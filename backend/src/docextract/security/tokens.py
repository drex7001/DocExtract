"""Random tokens, token hashing and short-lived signed payloads.

Bearer secrets (session cookies, email links, invitation links) are random and stored only as a
SHA-256 hash. Signed payloads (OIDC login state, the pending second login factor) are HMAC-SHA256
over a JSON body with an expiry, keyed per purpose from `SECRET_KEY`, so a token minted for one
purpose never verifies for another.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import timedelta
from typing import Any

import orjson
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from docextract import clock


def random_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def derive_key(secret: str, purpose: str, *, length: int = 32) -> bytes:
    """A purpose-bound subkey of a configured secret (HKDF-SHA256)."""
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=None, info=f"docextract/{purpose}".encode()).derive(
        secret.encode()
    )


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _b64decode(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


class BadSignatureError(ValueError):
    """The token was tampered with, expired, malformed, or minted for another purpose."""


class Signer:
    def __init__(self, secret: str, purpose: str) -> None:
        self._key = derive_key(secret, f"signer/{purpose}")

    def _mac(self, body: bytes) -> bytes:
        return hmac.new(self._key, body, hashlib.sha256).digest()

    def sign(self, payload: dict[str, Any], ttl: timedelta) -> str:
        expires = int((clock.utcnow() + ttl).timestamp())
        body = orjson.dumps({"exp": expires, "data": payload})
        return f"{_b64encode(body)}.{_b64encode(self._mac(body))}"

    def unsign(self, token: str) -> dict[str, Any]:
        try:
            body_part, mac_part = token.split(".", 1)
            body = _b64decode(body_part)
            mac = _b64decode(mac_part)
        except (ValueError, TypeError) as exc:
            raise BadSignatureError("malformed token") from exc
        if not hmac.compare_digest(mac, self._mac(body)):
            raise BadSignatureError("bad signature")
        decoded = orjson.loads(body)
        if not isinstance(decoded, dict) or not isinstance(decoded.get("data"), dict):
            raise BadSignatureError("malformed token")
        if int(decoded.get("exp", 0)) < clock.utcnow().timestamp():
            raise BadSignatureError("token expired")
        data: dict[str, Any] = decoded["data"]
        return data

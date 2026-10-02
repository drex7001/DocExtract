"""Enterprise licence keys (ARCHITECTURE.md §19): Ed25519-signed JSON, verified offline, no phone-home.

    dxl1.<base64url(payload JSON)>.<base64url(Ed25519 signature over "dxl1.<payload part>")>

The payload names the signing key (`kid`, a fingerprint of its public key), the licence (`lid`), the licensee, the
seat count (null: unlimited), the `ee/` features it unlocks, and when it was issued and expires (ISO 8601 UTC, `exp`
null: perpetual). Only keys listed in `keys.TRUSTED_KEYS` are accepted; the private keys never enter the repository
(`python -m docextract_ee.licensing keygen`).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from docextract.edition import EE_FEATURES, Licence

PREFIX = "dxl1"
MAX_LENGTH = 4096


class LicenceError(ValueError):
    """The licence key is malformed, signed by an unknown key, or its signature doesn't verify."""


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise LicenceError("the licence key is not valid base64url") from exc


def key_id(public_key: Ed25519PublicKey) -> str:
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = public_key.public_bytes(Encoding.Raw, PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16]


def public_key_from_b64(text: str) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(text))


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: Any, name: str) -> datetime:
    if not isinstance(value, str):
        raise LicenceError(f"`{name}` must be an ISO 8601 date-time")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise LicenceError(f"`{name}` must be an ISO 8601 date-time") from exc
    if parsed.tzinfo is None:
        raise LicenceError(f"`{name}` must carry a time zone")
    return parsed.astimezone(UTC)


def issue(
    private_key: Ed25519PrivateKey,
    *,
    licence_id: str,
    licensee: str,
    seats: int | None,
    features: list[str] | tuple[str, ...] = EE_FEATURES,
    issued_at: datetime,
    expires_at: datetime | None,
) -> str:
    unknown = sorted(set(features) - set(EE_FEATURES))
    if unknown:
        raise LicenceError(f"unknown feature(s): {', '.join(unknown)}")
    payload = {
        "v": 1,
        "kid": key_id(private_key.public_key()),
        "lid": licence_id,
        "licensee": licensee,
        "seats": seats,
        "features": sorted(set(features)),
        "iat": _timestamp(issued_at),
        "exp": _timestamp(expires_at) if expires_at is not None else None,
    }
    body = _b64encode(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signature = private_key.sign(f"{PREFIX}.{body}".encode("ascii"))
    return f"{PREFIX}.{body}.{_b64encode(signature)}"


def decode_unverified(token: str) -> dict[str, Any]:
    """The payload without checking the signature (for `inspect` and error messages only)."""
    parts = token.strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise LicenceError(f"not a DocExtract licence key (expected {PREFIX}.<payload>.<signature>)")
    try:
        payload = json.loads(_b64decode(parts[1]))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise LicenceError("the licence payload is not JSON") from exc
    if not isinstance(payload, dict):
        raise LicenceError("the licence payload is not a JSON object")
    return payload


def verify(token: str, trusted_keys: dict[str, Ed25519PublicKey]) -> Licence:
    token = token.strip()
    if len(token) > MAX_LENGTH:
        raise LicenceError("the licence key is too long")
    payload = decode_unverified(token)
    kid = payload.get("kid")
    public_key = trusted_keys.get(kid) if isinstance(kid, str) else None
    if public_key is None:
        raise LicenceError(f"the licence was signed by an unknown key ({kid!r}); is it for another product build?")
    signed, signature = token.rsplit(".", 1)
    try:
        public_key.verify(_b64decode(signature), signed.encode("ascii"))
    except InvalidSignature as exc:
        raise LicenceError("the licence signature does not verify (the key was altered or truncated)") from exc
    if payload.get("v") != 1:
        raise LicenceError(f"unsupported licence version {payload.get('v')!r}")
    seats = payload.get("seats")
    if seats is not None and (not isinstance(seats, int) or isinstance(seats, bool) or seats < 1):
        raise LicenceError("`seats` must be a positive integer or null")
    features = payload.get("features")
    if not isinstance(features, list) or not all(isinstance(f, str) for f in features):
        raise LicenceError("`features` must be a list of feature names")
    licensee, licence_id = payload.get("licensee"), payload.get("lid")
    if not isinstance(licensee, str) or not licensee or not isinstance(licence_id, str) or not licence_id:
        raise LicenceError("`licensee` and `lid` are required")
    expires = payload.get("exp")
    return Licence(
        licence_id=licence_id,
        licensee=licensee,
        seats=seats,
        features=frozenset(features) & frozenset(EE_FEATURES),
        issued_at=_parse_time(payload.get("iat"), "iat"),
        expires_at=None if expires is None else _parse_time(expires, "exp"),
        key_id=kid,  # type: ignore[arg-type]  # checked above: a str that is in trusted_keys
    )

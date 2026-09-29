"""API keys for the public API (ARCHITECTURE.md §6.2).

`dx_live_<32 base62>` / `dx_test_<32 base62>`. The first 8 characters of the secret, with the
`dx_<mode>_` prefix, are stored as the unique lookup `prefix`; the whole key only as SHA-256. The key
is shown once at creation. Verification: prefix lookup (SECURITY DEFINER, ids only) → load the row in
the key's tenant scope → constant-time hash compare → revocation → scope.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from fastapi import Request
from sqlalchemy import text, update

from docextract import clock
from docextract.api.limits import Bucket, enforce_org_limits, enforce_unauthenticated_limit
from docextract.auth.models import ApiKey
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError

Scope = Literal["extractions:write", "extractions:read", "templates:read"]
ALL_SCOPES: tuple[Scope, ...] = ("extractions:write", "extractions:read", "templates:read")
Mode = Literal["live", "test"]

_BASE62 = string.digits + string.ascii_letters
_SECRET_LEN = 32
_LOOKUP_CHARS = 8
_KEY_RE = re.compile(rf"^dx_(live|test)_[0-9A-Za-z]{{{_SECRET_LEN}}}$")
LAST_USED_INTERVAL = timedelta(minutes=1)


@dataclass(frozen=True)
class NewKey:
    key: str  # shown once
    prefix: str
    hash: bytes


@dataclass(frozen=True)
class ApiKeyContext:
    key_id: uuid.UUID
    org_id: uuid.UUID
    mode: Mode
    scopes: frozenset[str]


def generate_key(mode: Mode) -> NewKey:
    secret = "".join(secrets.choice(_BASE62) for _ in range(_SECRET_LEN))
    key = f"dx_{mode}_{secret}"
    return NewKey(key=key, prefix=key_prefix(key), hash=hash_key(key))


def key_prefix(key: str) -> str:
    return key[: key.index("_", 3) + 1 + _LOOKUP_CHARS]


def hash_key(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


def _invalid() -> APIError:
    return APIError(
        401,
        "invalid_api_key",
        "Missing or invalid API key. Send `Authorization: Bearer dx_live_…`.",
        headers={"WWW-Authenticate": "Bearer"},
    )


async def authenticate(db: Database, authorization: str | None) -> ApiKeyContext:
    scheme, _, key = (authorization or "").partition(" ")
    key = key.strip()
    if scheme.lower() != "bearer" or not _KEY_RE.match(key):
        raise _invalid()
    async with db.sessionmaker() as session:
        found = (
            await session.execute(
                text("SELECT api_key_id, organization_id FROM auth_api_key_lookup(:prefix)"),
                {"prefix": key_prefix(key)},
            )
        ).one_or_none()
    if found is None:
        hmac.compare_digest(hash_key(key), hash_key(key[::-1]))  # similar work on unknown prefixes
        raise _invalid()
    now = clock.utcnow()
    async with tenant_session(db, found.organization_id) as session:
        row = await session.get(ApiKey, found.api_key_id)
        if row is None or not hmac.compare_digest(row.hash, hash_key(key)):
            raise _invalid()
        if row.revoked_at is not None:
            raise APIError(403, "key_revoked", "This API key has been revoked.")
        if row.last_used_at is None or now - row.last_used_at >= LAST_USED_INTERVAL:
            await session.execute(update(ApiKey).where(ApiKey.id == row.id).values(last_used_at=now))
        mode: Mode = "test" if row.mode == "test" else "live"
        return ApiKeyContext(key_id=row.id, org_id=row.organization_id, mode=mode, scopes=frozenset(row.scopes))


def require_scope(scope: Scope, *, bucket: Bucket = "default") -> Callable[[Request], Awaitable[ApiKeyContext]]:
    """Dependency for `/v1` routes: a valid, unrevoked key carrying `scope`, within the org's rate
    limits for `bucket`. Requests without a valid key count against the client IP's limit."""

    async def dependency(request: Request) -> ApiKeyContext:
        db: Database = request.app.state.db
        try:
            context = await authenticate(db, request.headers.get("authorization"))
        except APIError as exc:
            if exc.status_code == 401:
                await enforce_unauthenticated_limit(request)
            raise
        await enforce_org_limits(request, context.org_id, bucket)
        if scope not in context.scopes:
            raise APIError(403, "insufficient_scope", f"This API key lacks the `{scope}` scope.", required_scope=scope)
        request.state.api_key = context
        return context

    return dependency

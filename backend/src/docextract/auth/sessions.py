"""Server-side sessions and their cookies (ARCHITECTURE.md §6.1).

The session cookie holds a random token; the database stores only its SHA-256. Idle timeout 12 h,
absolute 30 days; `last_seen_at` is written at most once a minute. The CSRF token of a signed-in
browser is an HMAC of the session token, so it rotates with the session (see `csrf.py`).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import uuid
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from docextract import clock
from docextract.auth.models import User, UserSession
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.security.tokens import derive_key, random_token, token_hash

SESSION_COOKIE = "__Host-dx_session"
CSRF_COOKIE = "__Host-dx_csrf"
MFA_COOKIE = "__Host-dx_mfa"
OIDC_COOKIE = "__Host-dx_oidc"

IDLE_TIMEOUT = timedelta(hours=12)
ABSOLUTE_TIMEOUT = timedelta(days=30)
TOUCH_INTERVAL = timedelta(minutes=1)


@dataclass(frozen=True)
class AuthUser:
    id: uuid.UUID
    email: str
    name: str
    email_verified: bool
    totp_enabled: bool
    has_password: bool
    is_platform_admin: bool

    @classmethod
    def from_model(cls, user: User) -> AuthUser:
        return cls(
            id=user.id,
            email=user.email,
            name=user.name,
            email_verified=user.email_verified_at is not None,
            totp_enabled=user.totp_enabled_at is not None,
            has_password=user.password_hash is not None,
            is_platform_admin=user.is_platform_admin,
        )


@dataclass(frozen=True)
class AuthContext:
    user: AuthUser
    session_id: uuid.UUID
    # The organization a platform operator is viewing read-only (M9), while that lasts.
    impersonating: uuid.UUID | None = None


async def create_session(session: AsyncSession, user_id: uuid.UUID, *, ip: str | None, user_agent: str | None) -> str:
    """Insert a session row (the caller's transaction must be scoped to `user_id`); returns the token."""
    token = random_token()
    now = clock.utcnow()
    session.add(
        UserSession(
            user_id=user_id,
            token_hash=token_hash(token),
            created_at=now,
            last_seen_at=now,
            expires_at=now + ABSOLUTE_TIMEOUT,
            ip=ip,
            user_agent=(user_agent or "")[:512] or None,
        )
    )
    return token


async def lookup_session(session: AsyncSession, token: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """(session id, user id) for a cookie token, before any scope is set (SECURITY DEFINER lookup)."""
    row = (
        await session.execute(text("SELECT session_id, user_id FROM auth_session_lookup(:h)"), {"h": token_hash(token)})
    ).one_or_none()
    return None if row is None else (row.session_id, row.user_id)


async def resolve_session(db: Database, token: str) -> AuthContext | None:
    async with db.sessionmaker() as session:
        found = await lookup_session(session, token)
    if found is None:
        return None
    session_id, user_id = found
    now = clock.utcnow()
    async with scoped_session(db, user_id=user_id) as session:
        row = await session.get(UserSession, session_id)
        user = await session.get(User, user_id)
        if row is None or user is None:
            return None
        if now >= row.expires_at or now - row.last_seen_at >= IDLE_TIMEOUT:
            await session.delete(row)
            return None
        if now - row.last_seen_at >= TOUCH_INTERVAL:
            row.last_seen_at = now
        impersonating = None
        if (
            user.is_platform_admin
            and row.impersonated_org_id is not None
            and row.impersonation_expires_at is not None
            and row.impersonation_expires_at > now
        ):
            impersonating = row.impersonated_org_id
        return AuthContext(user=AuthUser.from_model(user), session_id=session_id, impersonating=impersonating)


async def revoke_other_sessions(session: AsyncSession, user_id: uuid.UUID, keep: uuid.UUID | None) -> None:
    statement = delete(UserSession).where(UserSession.user_id == user_id)
    if keep is not None:
        statement = statement.where(UserSession.id != keep)
    await session.execute(statement)


def csrf_token_for_session(settings: Settings, session_token: str) -> str:
    key = derive_key(settings.secret_key.get_secret_value(), "csrf")
    digest = hmac.new(key, session_token.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _set_cookie(response: Response, name: str, value: str, *, max_age: int | None, httponly: bool) -> None:
    # `__Host-` cookies must be Secure, Path=/ and have no Domain (browsers enforce it).
    response.set_cookie(name, value, max_age=max_age, path="/", secure=True, httponly=httponly, samesite="lax")


def set_session_cookies(response: Response, settings: Settings, session_token: str) -> str:
    max_age = int(ABSOLUTE_TIMEOUT.total_seconds())
    _set_cookie(response, SESSION_COOKIE, session_token, max_age=max_age, httponly=True)
    return set_csrf_cookie(response, csrf_token_for_session(settings, session_token))


def set_csrf_cookie(response: Response, csrf: str) -> str:
    """Readable by the SPA (not HttpOnly): it echoes the value in X-CSRF-Token."""
    _set_cookie(response, CSRF_COOKIE, csrf, max_age=int(ABSOLUTE_TIMEOUT.total_seconds()), httponly=False)
    return csrf


def set_anonymous_csrf_cookie(response: Response) -> str:
    return set_csrf_cookie(response, random_token())


def set_short_cookie(response: Response, name: str, value: str, ttl: timedelta) -> None:
    _set_cookie(response, name, value, max_age=int(ttl.total_seconds()), httponly=True)


def delete_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/", secure=True, httponly=name != CSRF_COOKIE, samesite="lax")

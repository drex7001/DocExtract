"""Account operations shared by the auth routes, invitations, OIDC and the CLI."""

from __future__ import annotations

import re
import uuid
from datetime import datetime

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from docextract import clock
from docextract.audit.service import record
from docextract.auth.models import User
from docextract.auth.sessions import AuthUser, create_session, set_session_cookies
from docextract.config import Settings
from docextract.errors import APIError
from docextract.ids import encode_public_id
from docextract.security.tokens import token_hash

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s.]+$")


def normalize_email(value: str) -> str:
    email = value.strip().lower()
    if len(email) > 320 or not _EMAIL.match(email):
        raise APIError(400, "invalid_email", "Enter a valid email address.", field="email")
    return email


def user_public_id(user_id: uuid.UUID) -> str:
    return encode_public_id("usr", user_id)


async def find_user_id_by_email(session: AsyncSession, email: str) -> uuid.UUID | None:
    user_id: uuid.UUID | None = (
        await session.execute(text("SELECT auth_user_id_by_email(:email)"), {"email": email})
    ).scalar_one()
    return user_id


async def lookup_user_token(session: AsyncSession, token: str, purpose: str) -> tuple[uuid.UUID, uuid.UUID] | None:
    """(token id, user id) for an emailed token, before any scope is set."""
    row = (
        await session.execute(
            text("SELECT token_id, user_id FROM auth_user_token_lookup(:h, :purpose)"),
            {"h": token_hash(token), "purpose": purpose},
        )
    ).one_or_none()
    return None if row is None else (row.token_id, row.user_id)


def new_user(
    user_id: uuid.UUID,
    *,
    email: str,
    name: str,
    password_hash: str | None,
    verified_at: datetime | None,
    is_platform_admin: bool = False,
) -> User:
    """A User row to add in a transaction scoped to `user_id` (RLS: a user inserts only itself)."""
    now = clock.utcnow()
    return User(
        id=user_id,
        email=email,
        name=name.strip(),
        password_hash=password_hash,
        password_changed_at=now if password_hash else None,
        email_verified_at=verified_at,
        is_platform_admin=is_platform_admin,
        created_at=now,
    )


async def start_session(
    session: AsyncSession,
    response: Response,
    settings: Settings,
    request: Request,
    user: User,
    *,
    method: str,
) -> AuthUser:
    """Create a session for `user` (transaction scoped to the user), audit it, set the cookies."""
    ip = request.client.host if request.client else None
    token = await create_session(session, user.id, ip=ip, user_agent=request.headers.get("user-agent"))
    await record(session, "user.login", organization_id=None, actor_user_id=user.id, meta={"method": method}, ip=ip)
    set_session_cookies(response, settings, token)
    return AuthUser.from_model(user)

"""Login guards: plugins may refuse a password or OIDC sign-in after the credentials checked out — `ee/` does when an
organization that verified the user's email domain enforces SAML single sign-on (D-041). A refusal names where to
sign in instead."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from fastapi import Request

from docextract.db.engine import Database


@dataclass(frozen=True)
class LoginRefusal:
    message: str
    sso_url: str | None = None  # where the user signs in instead


# (database, user id, email, method: "password" | "oidc:<provider>") → a refusal, or None to allow
LoginGuard = Callable[[Database, uuid.UUID, str, str], Awaitable[LoginRefusal | None]]


async def check_login(request: Request, user_id: uuid.UUID, email: str, method: str) -> LoginRefusal | None:
    for guard in request.app.state.plugins.login_guards:
        refusal: LoginRefusal | None = await guard(request.app.state.db, user_id, email, method)
        if refusal is not None:
            return refusal
    return None

"""Response/request models shared by the auth and account routes (internal API)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from docextract.auth.service import user_public_id
from docextract.auth.sessions import AuthUser


class UserOut(BaseModel):
    id: str
    email: str
    name: str
    email_verified: bool
    totp_enabled: bool
    has_password: bool
    is_platform_admin: bool

    @classmethod
    def of(cls, user: AuthUser) -> UserOut:
        return cls(
            id=user_public_id(user.id),
            email=user.email,
            name=user.name,
            email_verified=user.email_verified,
            totp_enabled=user.totp_enabled,
            has_password=user.has_password,
            is_platform_admin=user.is_platform_admin,
        )


class Accepted(BaseModel):
    """Returned whether or not the account exists (no enumeration)."""

    status: Literal["accepted"] = "accepted"


class Done(BaseModel):
    status: Literal["ok"] = "ok"


class LoginResult(BaseModel):
    status: Literal["ok", "totp_required"]
    user: UserOut | None = None


class EmailIn(BaseModel):
    email: str = Field(max_length=320)


class TokenIn(BaseModel):
    token: str = Field(min_length=1, max_length=200)

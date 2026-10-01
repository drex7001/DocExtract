"""Identity tables: users, their login identities, email tokens, sessions, and org API keys.

RLS (migration 0002): user-owned rows are visible only with `app.user_id` set to their owner;
`users` rows are also visible to organizations the user belongs to; `api_keys` is a tenant table.
Pre-authentication lookups go through narrow SECURITY DEFINER functions that return ids only (D-004).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey


class User(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "users"
    __table_args__ = (CheckConstraint("email = lower(email)", name="email_lowercase"),)

    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200), server_default="")
    password_hash: Mapped[str | None] = mapped_column(Text)  # NULL: OIDC-only account
    password_changed_at: Mapped[datetime | None]
    email_verified_at: Mapped[datetime | None]
    totp_secret_enc: Mapped[bytes | None] = mapped_column(LargeBinary)  # envelope-encrypted
    totp_enabled_at: Mapped[datetime | None]  # NULL while enrolment is pending
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)  # replay protection
    recovery_code_hashes: Mapped[list[str]] = mapped_column(ARRAY(String(64)), server_default=text("'{}'"))
    is_platform_admin: Mapped[bool] = mapped_column(server_default=false())


class UserIdentity(UUIDv7PrimaryKey, CreatedAt, Base):
    """An external login (OIDC provider + subject) linked to a user."""

    __tablename__ = "user_identities"
    __table_args__ = (UniqueConstraint("provider", "subject", name="uq_user_identities_provider_subject"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    last_login_at: Mapped[datetime | None]


TOKEN_PURPOSES = ("verify_email", "reset_password")


class UserToken(UUIDv7PrimaryKey, CreatedAt, Base):
    """Single-use email link token (stored as SHA-256; the token itself exists only in the email)."""

    __tablename__ = "user_tokens"
    __table_args__ = (CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="purpose"),)

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(String(32))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class UserSession(UUIDv7PrimaryKey, CreatedAt, Base):
    """Server-side dashboard session (ARCHITECTURE.md §6.1); the cookie carries the token."""

    __tablename__ = "sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    last_seen_at: Mapped[datetime]
    expires_at: Mapped[datetime]  # absolute limit; the idle limit is last_seen_at + 12 h
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    # A platform operator viewing an organization read-only (M9), until `impersonation_expires_at`.
    impersonated_org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"))
    impersonation_expires_at: Mapped[datetime | None]


class ApiKey(UUIDv7PrimaryKey, CreatedAt, Base):
    """`dx_live_…` / `dx_test_…` (ARCHITECTURE.md §6.2). Belongs to the organization (D-024)."""

    __tablename__ = "api_keys"
    __table_args__ = (CheckConstraint("mode IN ('live', 'test')", name="mode"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    mode: Mapped[str] = mapped_column(String(8))
    prefix: Mapped[str] = mapped_column(String(32), unique=True)
    hash: Mapped[bytes] = mapped_column(LargeBinary)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(32)))
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

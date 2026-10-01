from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

ROLE_CHECK = "role IN ('owner', 'admin', 'developer', 'reviewer')"


class Organization(UUIDv7PrimaryKey, CreatedAt, Base):
    """The tenant. RLS on this table keys on `id` itself (a tenant sees only its own row); a user
    also sees the organizations they are a member of (`app.user_id`, migration 0002)."""

    __tablename__ = "organizations"

    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(63), unique=True)
    # The plan in force when billing is on (NULL: Free), kept by the subscription mirror or set by an operator.
    plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plans.id"))
    # Operator overrides on top of the plan (Enterprise contracts, §14.3): `included_pages`, `limits` (merged),
    # `features` (replaces the plan's), `monthly_price_usd` (revenue reporting).
    plan_overrides: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    storage_config_id: Mapped[uuid.UUID | None]  # FK to storage_configs added in M10


class Membership(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_memberships_organization_id_user_id"),
        CheckConstraint(ROLE_CHECK, name="role"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))


class Invitation(UUIDv7PrimaryKey, CreatedAt, Base):
    """Pending invitation by email. The link token is minted by the email task (NULL until sent)."""

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint(ROLE_CHECK, name="role"),
        Index(
            "uq_invitations_pending_email",
            "organization_id",
            "email",
            unique=True,
            postgresql_where=text("accepted_at IS NULL"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary, unique=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime]
    accepted_at: Mapped[datetime | None]

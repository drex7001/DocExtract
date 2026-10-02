from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ARRAY, CheckConstraint, ForeignKey, Index, LargeBinary, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

ROLE_CHECK = "role IN ('owner', 'admin', 'developer', 'reviewer', 'custom')"
# A member or invitation with role `custom` names the organization's custom role (M10); every other role names none.
CUSTOM_ROLE_CHECK = "(role = 'custom') = (custom_role_id IS NOT NULL)"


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
    # The organization's own bucket for new documents (§8.3, M10); NULL: the platform store.
    storage_config_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_configs.id", ondelete="SET NULL", use_alter=True)
    )


class CustomRole(UUIDv7PrimaryKey, CreatedAt, Base):
    """An organization-defined role: a name and a subset of the permission matrix (never the owner-only permissions).
    Core resolves it (`auth/deps.py`), so assignments keep working if the Enterprise licence lapses; creating and
    editing roles is an `ee/` feature (`custom_roles`)."""

    __tablename__ = "custom_roles"
    __table_args__ = (
        Index("uq_custom_roles_organization_id_name", "organization_id", func.lower(text("name")), unique=True),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(String(300), server_default="")
    permissions: Mapped[list[str]] = mapped_column(ARRAY(String(32)))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Membership(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "memberships"
    __table_args__ = (
        UniqueConstraint("organization_id", "user_id", name="uq_memberships_organization_id_user_id"),
        CheckConstraint(ROLE_CHECK, name="role"),
        CheckConstraint(CUSTOM_ROLE_CHECK, name="custom_role"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    custom_role_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("custom_roles.id", ondelete="RESTRICT"), index=True
    )


class Invitation(UUIDv7PrimaryKey, CreatedAt, Base):
    """Pending invitation by email. The link token is minted by the email task (NULL until sent)."""

    __tablename__ = "invitations"
    __table_args__ = (
        CheckConstraint(ROLE_CHECK, name="role"),
        CheckConstraint(CUSTOM_ROLE_CHECK, name="custom_role"),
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
    custom_role_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("custom_roles.id", ondelete="RESTRICT"), index=True
    )
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary, unique=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime]
    accepted_at: Mapped[datetime | None]

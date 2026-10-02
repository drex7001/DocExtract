"""Enterprise tables (the `ee` Alembic branch, revision ee_0001; D-018, D-041), all tenant data with forced RLS.

- `org_domains` — email domains an organization claims; SAML and SCIM act only on verified ones (DNS TXT record, or a
  platform admin's manual verification). A verified domain belongs to one organization.
- `sso_settings` — one row per organization: the SAML identity provider, the role new members get (SAML just-in-time
  accounts and SCIM), and whether SSO is enforced for the verified domains.
- `saml_assertions` — assertion ids already used (one-time use), until the assertion would have expired anyway.
- `scim_tokens` — bearer tokens of the identity provider's SCIM client (prefix + SHA-256, like API keys).
- `scim_users` / `scim_groups` / `scim_group_members` — what the identity provider provisioned: a user's SCIM state
  (active / deactivated, external id), groups and their members; a group may map to a role.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    ForeignKey,
    Index,
    LargeBinary,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

ASSIGNABLE_ROLES = ("admin", "developer", "reviewer", "custom")  # never `owner` from an identity provider
_ROLE_CHECK = "role IN ('admin', 'developer', 'reviewer', 'custom')"


class OrgDomain(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "org_domains"
    __table_args__ = (
        UniqueConstraint("organization_id", "domain", name="uq_org_domains_organization_id_domain"),
        CheckConstraint("domain = lower(domain)", name="domain_lowercase"),
        CheckConstraint("verified_method IS NULL OR verified_method IN ('dns', 'operator')", name="verified_method"),
        Index(
            "uq_org_domains_verified_domain", "domain", unique=True, postgresql_where=text("verified_at IS NOT NULL")
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    domain: Mapped[str] = mapped_column(String(253))
    verification_token: Mapped[str] = mapped_column(String(64))
    verified_at: Mapped[datetime | None]
    verified_method: Mapped[str | None] = mapped_column(String(16))
    verified_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_checked_at: Mapped[datetime | None]


class SsoSettings(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "sso_settings"
    __table_args__ = (
        UniqueConstraint("organization_id", name="uq_sso_settings_organization_id"),
        CheckConstraint("default_role IN ('admin', 'developer', 'reviewer', 'custom')", name="default_role"),
        CheckConstraint("(default_role = 'custom') = (default_custom_role_id IS NOT NULL)", name="default_custom_role"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    saml_enabled: Mapped[bool] = mapped_column(server_default=text("false"))
    idp_entity_id: Mapped[str | None] = mapped_column(Text)
    idp_sso_url: Mapped[str | None] = mapped_column(Text)
    idp_certificates: Mapped[list[str]] = mapped_column(ARRAY(Text), server_default=text("'{}'"))
    # Assertion attributes holding the email and display name; NULL: NameID (email format) / common names.
    email_attribute: Mapped[str | None] = mapped_column(String(255))
    name_attribute: Mapped[str | None] = mapped_column(String(255))
    default_role: Mapped[str] = mapped_column(String(16), server_default=text("'reviewer'"))
    default_custom_role_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("custom_roles.id", ondelete="RESTRICT"))
    # Members whose email is on a verified domain must sign in with SAML (owners keep their password: break-glass).
    enforce_sso: Mapped[bool] = mapped_column(server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SamlAssertion(Base):
    __tablename__ = "saml_assertions"
    __table_args__ = (PrimaryKeyConstraint("organization_id", "assertion_id", name="pk_saml_assertions"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    assertion_id: Mapped[str] = mapped_column(String(256))
    expires_at: Mapped[datetime]


class ScimToken(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "scim_tokens"

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(32), unique=True)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]


class ScimUser(CreatedAt, Base):
    __tablename__ = "scim_users"
    __table_args__ = (PrimaryKeyConstraint("organization_id", "user_id", name="pk_scim_users"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # The SCIM view of the person (a deactivated user is no member, so the organization can't read `users`).
    user_name: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(200), server_default="")
    external_id: Mapped[str | None] = mapped_column(String(255))
    active: Mapped[bool] = mapped_column(server_default=text("true"))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScimGroup(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "scim_groups"
    __table_args__ = (
        Index("uq_scim_groups_organization_id_name", "organization_id", func.lower(text("display_name")), unique=True),
        CheckConstraint(f"role IS NULL OR {_ROLE_CHECK}", name="role"),
        CheckConstraint("(role = 'custom') = (custom_role_id IS NOT NULL)", name="custom_role"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    display_name: Mapped[str] = mapped_column(String(255))
    external_id: Mapped[str | None] = mapped_column(String(255))
    # The role members of this group get (the highest of their groups'); NULL: the group grants no role.
    role: Mapped[str | None] = mapped_column(String(16))
    custom_role_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("custom_roles.id", ondelete="RESTRICT"))
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ScimGroupMember(Base):
    __tablename__ = "scim_group_members"
    __table_args__ = (PrimaryKeyConstraint("group_id", "user_id", name="pk_scim_group_members"),)

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), index=True)
    group_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("scim_groups.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)

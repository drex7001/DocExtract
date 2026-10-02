"""Enterprise tables (`ee` branch; M10, D-018, D-041): verified domains, SSO settings, used SAML assertions, SCIM
tokens, users, groups and group members — all tenant data with forced RLS; pre-authentication lookups (SCIM bearer
tokens, SSO discovery and enforcement by email domain) as narrow SECURITY DEFINER functions returning ids; and the
licence's seat count (users with a membership), which no tenant transaction could see.

Revision ID: ee_0001
Revises:
Create Date: 2026-10-02
"""

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import create_lookup_function, enable_tenant_rls

# An independent branch (no `depends_on`): `docextract migrate` upgrades core to its head first, then the plugin
# branches, so this revision always runs against the latest core schema (0010+), and core keeps its own row in
# alembic_version even if ee/ is removed later.
revision = "ee_0001"
down_revision = None
branch_labels = ("ee",)
depends_on = None

_ASSIGNABLE = "('admin', 'developer', 'reviewer', 'custom')"


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=op.f(f"fk_{table}_organization_id_organizations"),
        ondelete="CASCADE",
    )


def _fk(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        [column], [f"{target}.id"], name=op.f(f"fk_{table}_{column}_{target}"), ondelete=ondelete
    )


def _created_at() -> sa.Column[datetime]:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def _updated_at() -> sa.Column[datetime]:
    return sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "org_domains",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("domain", sa.String(length=253), nullable=False),
        sa.Column("verification_token", sa.String(length=64), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("verified_method", sa.String(length=16), nullable=True),
        sa.Column("verified_by", sa.Uuid(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.CheckConstraint("domain = lower(domain)", name=op.f("ck_org_domains_domain_lowercase")),
        sa.CheckConstraint(
            "verified_method IS NULL OR verified_method IN ('dns', 'operator')",
            name=op.f("ck_org_domains_verified_method"),
        ),
        _org_fk("org_domains"),
        _fk("org_domains", "verified_by", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_org_domains")),
        sa.UniqueConstraint("organization_id", "domain", name="uq_org_domains_organization_id_domain"),
    )
    op.create_index(
        "uq_org_domains_verified_domain",
        "org_domains",
        ["domain"],
        unique=True,
        postgresql_where=sa.text("verified_at IS NOT NULL"),
    )

    op.create_table(
        "sso_settings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("saml_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("idp_entity_id", sa.Text(), nullable=True),
        sa.Column("idp_sso_url", sa.Text(), nullable=True),
        sa.Column("idp_certificates", postgresql.ARRAY(sa.Text()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("email_attribute", sa.String(length=255), nullable=True),
        sa.Column("name_attribute", sa.String(length=255), nullable=True),
        sa.Column("default_role", sa.String(length=16), server_default=sa.text("'reviewer'"), nullable=False),
        sa.Column("default_custom_role_id", sa.Uuid(), nullable=True),
        sa.Column("enforce_sso", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(f"default_role IN {_ASSIGNABLE}", name=op.f("ck_sso_settings_default_role")),
        sa.CheckConstraint(
            "(default_role = 'custom') = (default_custom_role_id IS NOT NULL)",
            name=op.f("ck_sso_settings_default_custom_role"),
        ),
        _org_fk("sso_settings"),
        _fk("sso_settings", "default_custom_role_id", "custom_roles", "RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sso_settings")),
        sa.UniqueConstraint("organization_id", name="uq_sso_settings_organization_id"),
    )

    op.create_table(
        "saml_assertions",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("assertion_id", sa.String(length=256), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _org_fk("saml_assertions"),
        sa.PrimaryKeyConstraint("organization_id", "assertion_id", name="pk_saml_assertions"),
    )

    op.create_table(
        "scim_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("prefix", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        _org_fk("scim_tokens"),
        _fk("scim_tokens", "created_by", "users", "SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scim_tokens")),
        sa.UniqueConstraint("prefix", name=op.f("uq_scim_tokens_prefix")),
    )
    op.create_index(op.f("ix_scim_tokens_organization_id"), "scim_tokens", ["organization_id"])

    op.create_table(
        "scim_users",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("user_name", sa.String(length=320), nullable=False),
        sa.Column("display_name", sa.String(length=200), server_default=sa.text("''"), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=True),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        _created_at(),
        _updated_at(),
        _org_fk("scim_users"),
        _fk("scim_users", "user_id", "users", "CASCADE"),
        sa.PrimaryKeyConstraint("organization_id", "user_id", name="pk_scim_users"),
    )

    op.create_table(
        "scim_groups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("external_id", sa.String(length=255), nullable=True),
        sa.Column("role", sa.String(length=16), nullable=True),
        sa.Column("custom_role_id", sa.Uuid(), nullable=True),
        _created_at(),
        _updated_at(),
        sa.CheckConstraint(f"role IS NULL OR role IN {_ASSIGNABLE}", name=op.f("ck_scim_groups_role")),
        sa.CheckConstraint("(role = 'custom') = (custom_role_id IS NOT NULL)", name=op.f("ck_scim_groups_custom_role")),
        _org_fk("scim_groups"),
        _fk("scim_groups", "custom_role_id", "custom_roles", "RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scim_groups")),
    )
    op.create_index(
        "uq_scim_groups_organization_id_name",
        "scim_groups",
        ["organization_id", sa.text("lower(display_name)")],
        unique=True,
    )

    op.create_table(
        "scim_group_members",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("group_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        _org_fk("scim_group_members"),
        _fk("scim_group_members", "group_id", "scim_groups", "CASCADE"),
        _fk("scim_group_members", "user_id", "users", "CASCADE"),
        sa.PrimaryKeyConstraint("group_id", "user_id", name="pk_scim_group_members"),
    )
    op.create_index(op.f("ix_scim_group_members_organization_id"), "scim_group_members", ["organization_id"])
    op.create_index(op.f("ix_scim_group_members_user_id"), "scim_group_members", ["user_id"])

    for table in (
        "org_domains",
        "sso_settings",
        "saml_assertions",
        "scim_tokens",
        "scim_users",
        "scim_groups",
        "scim_group_members",
    ):
        enable_tenant_rls(table)

    # Pre-authentication lookups (D-004): ids only.
    create_lookup_function(
        "ee_domain_owner(p_domain text)",
        "uuid",
        "SELECT organization_id FROM org_domains WHERE domain = lower(p_domain) AND verified_at IS NOT NULL",
    )
    create_lookup_function(
        "ee_scim_token_lookup(p_prefix text)",
        "TABLE(token_id uuid, organization_id uuid)",
        "SELECT id, organization_id FROM scim_tokens WHERE prefix = p_prefix",
    )
    # The licence's seats: distinct users with at least one membership, across every organization.
    create_lookup_function("ee_licence_seats_used()", "bigint", "SELECT count(DISTINCT user_id) FROM memberships")


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

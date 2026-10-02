"""Self-host packaging & Enterprise (M10, ARCHITECTURE.md §7, §8.3, §10.3, §14.2; D-041): an organization's own
storage bucket (`storage_configs`, and which one each document was written to), its own LLM keys
(`llm_credentials`; calls made with them are flagged and their cost kept apart), custom roles (resolved by core, so
they keep applying when the licence lapses; managed through `ee/`), and the BYO-LLM add-on on subscriptions.

Revision ID: 0010
Revises: 0009
Create Date: 2026-10-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import enable_tenant_rls

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=op.f(f"fk_{table}_organization_id_organizations"),
        ondelete="CASCADE",
    )


def _user_fk(table: str, column: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], ["users.id"], name=op.f(f"fk_{table}_{column}_users"), ondelete="SET NULL")


def upgrade() -> None:
    # --- custom roles ------------------------------------------------------------------------------------------
    op.create_table(
        "custom_roles",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=300), server_default=sa.text("''"), nullable=False),
        sa.Column("permissions", postgresql.ARRAY(sa.String(length=32)), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        _org_fk("custom_roles"),
        _user_fk("custom_roles", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_custom_roles")),
    )
    op.create_index(
        "uq_custom_roles_organization_id_name",
        "custom_roles",
        ["organization_id", sa.text("lower(name)")],
        unique=True,
    )
    enable_tenant_rls("custom_roles")
    for table in ("memberships", "invitations"):
        op.drop_constraint(op.f(f"ck_{table}_role"), table, type_="check")
        op.create_check_constraint(
            op.f(f"ck_{table}_role"), table, "role IN ('owner', 'admin', 'developer', 'reviewer', 'custom')"
        )
        op.add_column(table, sa.Column("custom_role_id", sa.Uuid(), nullable=True))
        op.create_foreign_key(
            op.f(f"fk_{table}_custom_role_id_custom_roles"),
            table,
            "custom_roles",
            ["custom_role_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_custom_role"), table, "(role = 'custom') = (custom_role_id IS NOT NULL)"
        )
        op.create_index(op.f(f"ix_{table}_custom_role_id"), table, ["custom_role_id"])

    # --- BYO storage (§8.3) -----------------------------------------------------------------------------------
    op.create_table(
        "storage_configs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("options_enc", sa.LargeBinary(), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        _org_fk("storage_configs"),
        _user_fk("storage_configs", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_configs")),
    )
    op.create_index(op.f("ix_storage_configs_organization_id"), "storage_configs", ["organization_id"])
    enable_tenant_rls("storage_configs")
    op.create_foreign_key(
        op.f("fk_organizations_storage_config_id_storage_configs"),
        "organizations",
        "storage_configs",
        ["storage_config_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("extractions", sa.Column("storage_config_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_extractions_storage_config_id_storage_configs"),
        "extractions",
        "storage_configs",
        ["storage_config_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_extractions_storage_config_id",
        "extractions",
        ["storage_config_id"],
        postgresql_where=sa.text("storage_config_id IS NOT NULL"),
    )

    # --- BYO LLM keys (§10.3) ---------------------------------------------------------------------------------
    op.create_table(
        "llm_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("api_key_enc", sa.LargeBinary(), nullable=False),
        sa.Column("key_hint", sa.String(length=8), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("provider IN ('openai', 'anthropic', 'gemini')", name=op.f("ck_llm_credentials_provider")),
        _org_fk("llm_credentials"),
        _user_fk("llm_credentials", "created_by"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_credentials")),
        sa.UniqueConstraint("organization_id", "provider", name="uq_llm_credentials_organization_id_provider"),
    )
    enable_tenant_rls("llm_credentials")
    op.add_column("llm_calls", sa.Column("byo", sa.Boolean(), server_default=sa.text("false"), nullable=False))
    op.add_column(
        "usage_daily",
        sa.Column("byo_llm_cost_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False),
    )

    # --- the BYO-LLM add-on (§14.2) ----------------------------------------------------------------------------
    op.add_column(
        "subscriptions",
        sa.Column("addons", postgresql.ARRAY(sa.String(length=32)), server_default=sa.text("'{}'"), nullable=False),
    )


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

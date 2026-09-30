"""Webhooks: `webhook_endpoints` (envelope-encrypted secrets, one default per org) and `webhook_deliveries`
(the delivery log), both with forced RLS; a SECURITY DEFINER purge of old deliveries for the maintenance task.

Revision ID: 0005
Revises: 0004
Create Date: 2026-09-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import app_role, enable_tenant_rls

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=op.f(f"fk_{table}_organization_id_organizations"),
        ondelete="CASCADE",
    )


def _timestamp(name: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    role = app_role()

    op.create_table(
        "webhook_endpoints",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("description", sa.String(length=200), nullable=True),
        sa.Column("events", postgresql.ARRAY(sa.String(length=40)), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("secret_enc", sa.LargeBinary(), nullable=False),
        sa.Column("previous_secret_enc", sa.LargeBinary(), nullable=True),
        _timestamp("previous_secret_expires_at"),
        sa.Column("consecutive_failures", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _timestamp("disabled_at"),
        sa.Column("disabled_reason", sa.String(length=64), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _timestamp("updated_at", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_webhook_endpoints_created_by_users"), ondelete="SET NULL"
        ),
        _org_fk("webhook_endpoints"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_endpoints")),
    )
    op.create_index(
        "ix_webhook_endpoints_organization_id_created_at", "webhook_endpoints", ["organization_id", "created_at"]
    )
    op.create_index(
        "uq_webhook_endpoints_default",
        "webhook_endpoints",
        ["organization_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_id", sa.Uuid(), nullable=True),
        sa.Column("extraction_id", sa.Uuid(), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("event", sa.String(length=40), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _timestamp("next_attempt_at"),
        _timestamp("last_attempt_at"),
        sa.Column("last_status_code", sa.Integer(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("response_snippet", sa.Text(), nullable=True),
        sa.Column("response_ms", sa.Integer(), nullable=True),
        sa.Column("resend_of", sa.Uuid(), nullable=True),
        _timestamp("delivered_at"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("kind IN ('endpoint', 'override', 'test')", name=op.f("ck_webhook_deliveries_kind")),
        sa.CheckConstraint(
            "status IN ('pending', 'succeeded', 'failed', 'cancelled')", name=op.f("ck_webhook_deliveries_status")
        ),
        sa.ForeignKeyConstraint(
            ["endpoint_id"],
            ["webhook_endpoints.id"],
            name=op.f("fk_webhook_deliveries_endpoint_id_webhook_endpoints"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["extractions.id"],
            name=op.f("fk_webhook_deliveries_extraction_id_extractions"),
            ondelete="SET NULL",
        ),
        _org_fk("webhook_deliveries"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_webhook_deliveries")),
    )
    op.create_index(
        "ix_webhook_deliveries_organization_id_created_at", "webhook_deliveries", ["organization_id", "created_at"]
    )
    op.create_index("ix_webhook_deliveries_endpoint_id_created_at", "webhook_deliveries", ["endpoint_id", "created_at"])

    for table in ("webhook_endpoints", "webhook_deliveries"):
        enable_tenant_rls(table)

    # The delivery log is kept 30 days; the maintenance task purges older rows across tenants without the admin
    # role. Only finished deliveries (never a pending retry) older than the cutoff are removed.
    op.execute(
        "CREATE FUNCTION purge_old_webhook_deliveries(p_before timestamptz) RETURNS integer "
        "LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$ "
        "WITH purged AS (DELETE FROM webhook_deliveries WHERE created_at < p_before AND status <> 'pending' "
        "RETURNING 1) SELECT count(*)::integer FROM purged $$"
    )
    op.execute("REVOKE ALL ON FUNCTION purge_old_webhook_deliveries(timestamptz) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION purge_old_webhook_deliveries(timestamptz) TO "{role}"')


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

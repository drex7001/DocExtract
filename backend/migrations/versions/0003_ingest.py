"""Storage & ingest: templates, template versions, extractions, extraction results, idempotency keys;
RLS on all of them (built-in templates readable by every org, D-004); a narrow SECURITY DEFINER
purge of expired idempotency keys for the maintenance task.

Revision ID: 0003
Revises: 0002
Create Date: 2026-09-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import app_role, enable_tenant_rls

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _id() -> sa.Column[object]:
    return sa.Column("id", sa.Uuid(), nullable=False)


def _created_at() -> sa.Column[object]:
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=op.f(f"fk_{table}_organization_id_organizations"),
        ondelete="CASCADE",
    )


def upgrade() -> None:
    role = app_role()

    op.create_table(
        "templates",
        _id(),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        _org_fk("templates"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_templates")),
        sa.UniqueConstraint(
            "organization_id", "key", name="uq_templates_organization_id_key", postgresql_nulls_not_distinct=True
        ),
    )

    op.create_table(
        "template_versions",
        _id(),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("definition", postgresql.JSONB(), nullable=False),
        sa.Column("compiled_schema", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _created_at(),
        sa.CheckConstraint("status IN ('draft', 'published')", name=op.f("ck_template_versions_status")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_template_versions_version_positive")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_template_versions_created_by_users"), ondelete="SET NULL"
        ),
        _org_fk("template_versions"),
        sa.ForeignKeyConstraint(
            ["template_id"],
            ["templates.id"],
            name=op.f("fk_template_versions_template_id_templates"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_template_versions")),
        sa.UniqueConstraint("template_id", "version", name="uq_template_versions_template_id_version"),
    )

    op.create_table(
        "extractions",
        _id(),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("api_key_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("template_version_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("failure_code", sa.String(length=32), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column("file_name", sa.String(length=255), nullable=True),
        sa.Column("file_mime", sa.String(length=64), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=True),
        sa.Column("storage_key", sa.String(length=512), nullable=True),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("input_route", sa.String(length=8), nullable=True),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column("metadata", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("webhook_url", sa.Text(), nullable=True),
        sa.Column(
            "review_reasons", postgresql.ARRAY(sa.String(length=32)), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("billed_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        _created_at(),
        sa.CheckConstraint(
            "input_route IS NULL OR input_route IN ('text', 'image', 'mixed')", name=op.f("ck_extractions_input_route")
        ),
        sa.CheckConstraint("mode IN ('live', 'test')", name=op.f("ck_extractions_mode")),
        sa.CheckConstraint("source IN ('api', 'dashboard')", name=op.f("ck_extractions_source")),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'needs_review', 'approved', 'failed')",
            name=op.f("ck_extractions_status"),
        ),
        sa.ForeignKeyConstraint(
            ["api_key_id"], ["api_keys.id"], name=op.f("fk_extractions_api_key_id_api_keys"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"], ["users.id"], name=op.f("fk_extractions_approved_by_users"), ondelete="SET NULL"
        ),
        _org_fk("extractions"),
        sa.ForeignKeyConstraint(
            ["template_version_id"],
            ["template_versions.id"],
            name=op.f("fk_extractions_template_version_id_template_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_extractions_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extractions")),
    )
    op.create_index("ix_extractions_organization_id_id", "extractions", ["organization_id", "id"])
    op.create_index("ix_extractions_organization_id_status_id", "extractions", ["organization_id", "status", "id"])
    op.create_index("ix_extractions_organization_id_created_at", "extractions", ["organization_id", "created_at"])

    op.create_table(
        "extraction_results",
        _id(),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=True),
        sa.Column("validation", postgresql.JSONB(), nullable=True),
        sa.Column("provider", sa.String(length=32), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        _created_at(),
        sa.CheckConstraint("kind IN ('raw', 'validated', 'corrected')", name=op.f("ck_extraction_results_kind")),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_extraction_results_created_by_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["extractions.id"],
            name=op.f("fk_extraction_results_extraction_id_extractions"),
            ondelete="CASCADE",
        ),
        _org_fk("extraction_results"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_extraction_results")),
    )
    op.create_index(op.f("ix_extraction_results_extraction_id"), "extraction_results", ["extraction_id"])

    op.create_table(
        "idempotency_keys",
        _id(),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=255), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _created_at(),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["extractions.id"],
            name=op.f("fk_idempotency_keys_extraction_id_extractions"),
            ondelete="CASCADE",
        ),
        _org_fk("idempotency_keys"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_idempotency_keys")),
        sa.UniqueConstraint("organization_id", "key", name="uq_idempotency_keys_organization_id_key"),
    )
    op.create_index(op.f("ix_idempotency_keys_expires_at"), "idempotency_keys", ["expires_at"])

    # --- Row-Level Security -------------------------------------------------------------------
    # Built-in templates (organization_id IS NULL) are readable by every org; writes need the org.
    enable_tenant_rls("templates", shared_null_rows=True)
    enable_tenant_rls("template_versions", shared_null_rows=True)
    for table in ("extractions", "extraction_results", "idempotency_keys"):
        enable_tenant_rls(table)

    # Expired idempotency keys hold no data worth keeping; the maintenance task purges them across
    # tenants without the admin role. Deletes only rows past their expiry; returns the count.
    op.execute(
        "CREATE FUNCTION purge_expired_idempotency_keys(p_now timestamptz) RETURNS integer "
        "LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$ "
        "WITH purged AS (DELETE FROM idempotency_keys WHERE expires_at < p_now RETURNING 1) "
        "SELECT count(*)::integer FROM purged $$"
    )
    op.execute("REVOKE ALL ON FUNCTION purge_expired_idempotency_keys(timestamptz) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION purge_expired_idempotency_keys(timestamptz) TO "{role}"')


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

"""Pipeline & LLM router: `llm_calls`, `usage_daily`, `field_corrections` (tenant RLS), `provider_health`
(breaker state shared by workers — platform data, no organization), pipeline columns on `extractions`
and `extraction_results`, and a narrow SECURITY DEFINER lookup for the orphan-blob sweep.

Revision ID: 0004
Revises: 0003
Create Date: 2026-09-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import app_role, enable_tenant_rls

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=op.f(f"fk_{table}_organization_id_organizations"),
        ondelete="CASCADE",
    )


def _count(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Integer(), server_default=sa.text("0"), nullable=False)


def upgrade() -> None:
    role = app_role()

    op.add_column("extractions", _count("rendered_pages"))
    op.add_column("extractions", sa.Column("classification", postgresql.JSONB(), nullable=True))
    op.add_column(
        "extractions",
        sa.Column("llm_cost_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("extractions", sa.Column("unavailable_since", sa.DateTime(timezone=True), nullable=True))
    op.add_column("extraction_results", sa.Column("fallback_depth", sa.Integer(), nullable=True))

    op.create_table(
        "llm_calls",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("fallback_depth", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error_class", sa.String(length=32), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("reasoning_tokens", sa.Integer(), nullable=False),
        sa.Column("cached_tokens", sa.Integer(), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=False),
        sa.Column("cost_usd", sa.Numeric(precision=12, scale=6), nullable=False),
        sa.Column("prompt_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("purpose IN ('classify', 'extract', 'escalate')", name=op.f("ck_llm_calls_purpose")),
        sa.CheckConstraint("status IN ('ok', 'error', 'skipped')", name=op.f("ck_llm_calls_status")),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["extractions.id"],
            name=op.f("fk_llm_calls_extraction_id_extractions"),
            ondelete="CASCADE",
        ),
        _org_fk("llm_calls"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_llm_calls")),
    )
    op.create_index(op.f("ix_llm_calls_extraction_id"), "llm_calls", ["extraction_id"])
    op.create_index("ix_llm_calls_organization_id_created_at", "llm_calls", ["organization_id", "created_at"])

    op.create_table(
        "provider_health",
        sa.Column("provider", sa.String(length=64), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("open_count", sa.Integer(), nullable=False),
        sa.Column("open_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("probe_started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_class", sa.String(length=32), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("state IN ('closed', 'open', 'half_open')", name=op.f("ck_provider_health_state")),
        sa.PrimaryKeyConstraint("provider", "model", name=op.f("pk_provider_health")),
    )

    op.create_table(
        "usage_daily",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        _count("documents"),
        _count("pages"),
        _count("auto_completed"),
        _count("needs_review"),
        _count("failed"),
        sa.Column("llm_cost_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False),
        _count("fallback_calls"),
        _org_fk("usage_daily"),
        sa.PrimaryKeyConstraint("organization_id", "date", name=op.f("pk_usage_daily")),
    )

    op.create_table(
        "field_corrections",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("template_version_id", sa.Uuid(), nullable=False),
        sa.Column("field_path", sa.String(length=255), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        _count("extracted_count"),
        _count("corrected_count"),
        _org_fk("field_corrections"),
        sa.ForeignKeyConstraint(
            ["template_version_id"],
            ["template_versions.id"],
            name=op.f("fk_field_corrections_template_version_id_template_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "organization_id", "template_version_id", "field_path", "date", name=op.f("pk_field_corrections")
        ),
    )

    for table in ("llm_calls", "usage_daily", "field_corrections"):
        enable_tenant_rls(table)

    # The orphan-blob sweep lists storage folders (org_<id>/ext_<id>/) across tenants and must learn which
    # extractions still exist, without the admin role. Ids in, ids out: nothing else is visible.
    op.execute(
        "CREATE FUNCTION live_extraction_ids(p_ids uuid[]) RETURNS SETOF uuid "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$ "
        "SELECT id FROM extractions WHERE id = ANY(p_ids) AND deleted_at IS NULL $$"
    )
    op.execute("REVOKE ALL ON FUNCTION live_extraction_ids(uuid[]) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION live_extraction_ids(uuid[]) TO "{role}"')


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

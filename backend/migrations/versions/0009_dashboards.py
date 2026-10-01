"""Dashboards (M9, ARCHITECTURE.md §15): two more rollups written in the pipeline's persist transaction —
`usage_breakdown_daily` (documents, pages and LLM cost per day by API key, template and source) and
`processing_times_daily` (a histogram of upload-to-finish times, for p50/p95) — both with tenant RLS and backfilled
here from the extractions already finished; a SECURITY DEFINER listing of days whose rollups are missing (the hourly
backfill); the operator console's provider kill-switch (`provider_health.forced_open`) and read-only impersonation
(`sessions.impersonated_org_id`); and indexes for its cross-tenant time-window queries.

Revision ID: 0009
Revises: 0008
Create Date: 2026-10-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from docextract.db.migration_helpers import app_role, enable_tenant_rls

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

# Upper bounds (seconds) of the processing-time buckets; the last bucket is everything slower. Mirrored by
# `analytics/rollups.py` `DURATION_BUCKETS_S` (test_rollup_buckets_match_the_migration).
BUCKETS_S = (2, 4, 6, 8, 10, 15, 20, 30, 45, 60, 90, 120, 180, 300, 600, 1800, 3600)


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
        "usage_breakdown_daily",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("dimension", sa.String(length=16), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("documents", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("llm_cost_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False),
        sa.CheckConstraint(
            "dimension IN ('api_key', 'template', 'source')", name=op.f("ck_usage_breakdown_daily_dimension")
        ),
        _org_fk("usage_breakdown_daily"),
        sa.PrimaryKeyConstraint("organization_id", "date", "dimension", "key", name=op.f("pk_usage_breakdown_daily")),
    )
    op.create_table(
        "processing_times_daily",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("bucket", sa.SmallInteger(), nullable=False),
        sa.Column("count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _org_fk("processing_times_daily"),
        sa.PrimaryKeyConstraint("organization_id", "date", "bucket", name=op.f("pk_processing_times_daily")),
    )
    for table in ("usage_breakdown_daily", "processing_times_daily"):
        enable_tenant_rls(table)

    op.add_column(
        "provider_health", sa.Column("forced_open", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )
    op.add_column("provider_health", sa.Column("forced_reason", sa.Text(), nullable=True))
    op.add_column("provider_health", sa.Column("forced_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("sessions", sa.Column("impersonated_org_id", sa.Uuid(), nullable=True))
    op.add_column("sessions", sa.Column("impersonation_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_foreign_key(
        op.f("fk_sessions_impersonated_org_id_organizations"),
        "sessions",
        "organizations",
        ["impersonated_org_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # The operator console's time windows across organizations.
    op.create_index("ix_llm_calls_created_at", "llm_calls", ["created_at"])
    op.create_index(
        "ix_extractions_failed_completed_at",
        "extractions",
        ["completed_at"],
        postgresql_where=sa.text("status = 'failed'"),
    )
    op.create_index("ix_webhook_deliveries_created_at", "webhook_deliveries", ["created_at"])

    # Days with finished documents whose rollups are missing (documents finished before the rollups existed, or
    # rows lost to a restore): the hourly backfill fills them from the extractions, never touching existing rows.
    op.execute(
        "CREATE FUNCTION rollup_gaps(p_since date) "
        "RETURNS TABLE(organization_id uuid, day date, usage boolean, breakdown boolean, times boolean) "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$ "
        "WITH days AS (SELECT DISTINCT e.organization_id, (e.completed_at AT TIME ZONE 'UTC')::date AS day "
        "  FROM extractions e WHERE e.completed_at >= p_since AND e.status <> 'queued' "
        "  AND e.status <> 'processing' AND e.deleted_at IS NULL) "
        "SELECT d.organization_id, d.day, "
        "  NOT EXISTS (SELECT 1 FROM usage_daily u WHERE u.organization_id = d.organization_id AND u.date = d.day), "
        "  NOT EXISTS (SELECT 1 FROM usage_breakdown_daily b "
        "    WHERE b.organization_id = d.organization_id AND b.date = d.day), "
        "  NOT EXISTS (SELECT 1 FROM processing_times_daily t "
        "    WHERE t.organization_id = d.organization_id AND t.date = d.day) "
        "FROM days d $$"
    )
    op.execute("REVOKE ALL ON FUNCTION rollup_gaps(date) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION rollup_gaps(date) TO "{role}"')

    # Backfill the new rollups from what is already finished (each extraction's latest run; runs replaced by a
    # re-run before M9 are not recoverable). The pipeline keeps them up to date from here on.
    finished = (
        "FROM extractions e WHERE e.completed_at IS NOT NULL AND e.deleted_at IS NULL "
        "AND e.status IN ('completed', 'needs_review', 'approved', 'failed')"
    )
    op.execute(
        "INSERT INTO usage_breakdown_daily (organization_id, date, dimension, key, documents, pages, llm_cost_usd) "
        "SELECT organization_id, day, dimension, key, count(*), sum(pages), sum(cost) FROM ("
        "  SELECT e.organization_id, (e.completed_at AT TIME ZONE 'UTC')::date AS day, "
        "    COALESCE(e.page_count, 0) AS pages, e.llm_cost_usd AS cost, "
        "    e.source AS source_key, COALESCE(e.api_key_id::text, '') AS key_key, e.template_key AS template_key "
        f"  {finished}) f "
        "CROSS JOIN LATERAL (VALUES ('source', f.source_key), ('api_key', f.key_key), ('template', f.template_key)) "
        "  AS v(dimension, key) "
        "GROUP BY organization_id, day, dimension, key"
    )
    buckets = ", ".join(str(bound) for bound in BUCKETS_S)
    op.execute(
        "INSERT INTO processing_times_daily (organization_id, date, bucket, count) "
        "SELECT e.organization_id, (e.completed_at AT TIME ZONE 'UTC')::date, "
        f"  width_bucket(EXTRACT(EPOCH FROM e.completed_at - e.queued_at), ARRAY[{buckets}]::numeric[]), count(*) "
        f"{finished} AND e.queued_at IS NOT NULL GROUP BY 1, 2, 3"
    )


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

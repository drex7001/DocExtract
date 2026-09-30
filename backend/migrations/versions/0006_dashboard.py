"""Dashboard core: extraction runs (a user re-run reprocesses the same extraction; results carry the run
they belong to), the LLM route of the current run and its own cost (the per-document cost cap applies per
run), a search column for the documents page, retention purges (`purged_at`), and a narrow SECURITY DEFINER
lookup of the extractions past their organization's retention period for the maintenance task.

Revision ID: 0006
Revises: 0005
Create Date: 2026-09-30
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from docextract.db.migration_helpers import app_role

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = app_role()

    op.add_column("extractions", sa.Column("run", sa.Integer(), server_default=sa.text("1"), nullable=False))
    op.add_column(
        "extractions", sa.Column("llm_route", sa.String(length=16), server_default=sa.text("'extract'"), nullable=False)
    )
    op.create_check_constraint(op.f("ck_extractions_llm_route"), "extractions", "llm_route IN ('extract', 'escalate')")
    op.add_column(
        "extractions",
        sa.Column("run_llm_cost_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False),
    )
    op.execute("UPDATE extractions SET run_llm_cost_usd = llm_cost_usd")
    op.add_column("extractions", sa.Column("search_text", sa.Text(), nullable=True))
    op.add_column("extractions", sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_extractions_retention",
        "extractions",
        ["created_at"],
        postgresql_where=sa.text("purged_at IS NULL AND deleted_at IS NULL"),
    )
    op.add_column("extraction_results", sa.Column("run", sa.Integer(), server_default=sa.text("1"), nullable=False))

    # Retention (ARCHITECTURE.md §8.3): `organizations.settings.retention_days` — absent → the default,
    # JSON null → kept forever, a number → that many days (clamped to 1..3650).
    op.execute(
        "CREATE FUNCTION retention_due_extractions(p_default_days integer, p_now timestamptz, p_limit integer) "
        "RETURNS TABLE(organization_id uuid, extraction_id uuid) "
        "LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public AS $$ "
        "WITH policy AS ("
        "  SELECT o.id, CASE"
        "    WHEN NOT (o.settings ? 'retention_days') THEN p_default_days"
        "    WHEN jsonb_typeof(o.settings -> 'retention_days') = 'null' THEN NULL"
        "    WHEN jsonb_typeof(o.settings -> 'retention_days') = 'number'"
        "      THEN LEAST(3650, GREATEST(1, floor((o.settings ->> 'retention_days')::numeric)))::integer"
        "    ELSE p_default_days END AS days"
        "  FROM organizations o) "
        "SELECT e.organization_id, e.id FROM extractions e JOIN policy p ON p.id = e.organization_id "
        "WHERE p.days IS NOT NULL AND e.purged_at IS NULL AND e.deleted_at IS NULL "
        "AND e.status NOT IN ('queued', 'processing') "
        "AND e.created_at < p_now - make_interval(days => p.days) "
        "ORDER BY e.id LIMIT p_limit $$"
    )
    op.execute("REVOKE ALL ON FUNCTION retention_due_extractions(integer, timestamptz, integer) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION retention_due_extractions(integer, timestamptz, integer) TO "{role}"')


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

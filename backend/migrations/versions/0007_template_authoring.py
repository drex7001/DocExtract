"""Template authoring (M7): drafts (at most one per template, with a revision that guards concurrent saves),
who published a version, test-on-sample runs (`template_tests`, tenant RLS) and the LLM calls they made, and a
SECURITY DEFINER purge of test-run data after 24 h for the maintenance task (D-035).

Revision ID: 0007
Revises: 0006
Create Date: 2026-10-01
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import app_role, enable_tenant_rls

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    role = app_role()

    op.add_column("template_versions", sa.Column("revision", sa.Integer(), server_default=sa.text("1"), nullable=False))
    op.add_column("template_versions", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("template_versions", sa.Column("published_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_template_versions_published_by_users"),
        "template_versions",
        "users",
        ["published_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "uq_template_versions_one_draft",
        "template_versions",
        ["template_id"],
        unique=True,
        postgresql_where=sa.text("status = 'draft'"),
    )

    op.create_table(
        "template_tests",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("template_id", sa.Uuid(), nullable=False),
        sa.Column("extraction_id", sa.Uuid(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("definition", postgresql.JSONB(), nullable=True),
        sa.Column("compiled_schema", postgresql.JSONB(), nullable=True),
        sa.Column("data", postgresql.JSONB(), nullable=True),
        sa.Column("validation", postgresql.JSONB(), nullable=True),
        sa.Column("review_reasons", postgresql.JSONB(), nullable=True),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=True),
        sa.Column("fallback_depth", sa.Integer(), nullable=True),
        sa.Column("escalated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("input_route", sa.String(length=16), nullable=True),
        sa.Column("pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("billed_pages", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("llm_cost_usd", sa.Numeric(precision=12, scale=6), server_default=sa.text("0"), nullable=False),
        sa.Column("failure_code", sa.String(length=32), nullable=True),
        sa.Column("failure_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("purged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'processing', 'completed', 'needs_review', 'failed')",
            name=op.f("ck_template_tests_status"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name=op.f("fk_template_tests_organization_id_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["template_id"], ["templates.id"], name=op.f("fk_template_tests_template_id_templates"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["extractions.id"],
            name=op.f("fk_template_tests_extraction_id_extractions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_template_tests_created_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_template_tests")),
    )
    op.create_index("ix_template_tests_template_id_created_at", "template_tests", ["template_id", "created_at"])
    op.create_index(op.f("ix_template_tests_extraction_id"), "template_tests", ["extraction_id"])
    enable_tenant_rls("template_tests")

    op.add_column("llm_calls", sa.Column("template_test_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_llm_calls_template_test_id_template_tests"),
        "llm_calls",
        "template_tests",
        ["template_test_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(op.f("ix_llm_calls_template_test_id"), "llm_calls", ["template_test_id"])

    # Test runs show a document's data to the builder for 24 h; then the definition and the result are nulled
    # (the row stays: pages, cost and status are usage records). Finished runs only; a run still unfinished
    # two hours after it was queued (its worker died past every retry) is failed and not charged.
    op.execute(
        "CREATE FUNCTION purge_template_test_data(p_before timestamptz, p_now timestamptz) RETURNS integer "
        "LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = pg_catalog, public AS $$ "
        "WITH abandoned AS (UPDATE template_tests SET status = 'failed', failure_code = 'extraction_failed', "
        "failure_message = 'The test did not finish.', billed_pages = 0, finished_at = p_now "
        "WHERE status IN ('queued', 'processing') AND created_at < p_now - interval '2 hours' RETURNING 1), "
        "purged AS (UPDATE template_tests SET definition = NULL, compiled_schema = NULL, data = NULL, "
        "validation = NULL, purged_at = p_now WHERE created_at < p_before AND purged_at IS NULL "
        "AND status NOT IN ('queued', 'processing') RETURNING 1) SELECT count(*)::integer FROM purged $$"
    )
    op.execute("REVOKE ALL ON FUNCTION purge_template_test_data(timestamptz, timestamptz) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION purge_template_test_data(timestamptz, timestamptz) TO "{role}"')


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

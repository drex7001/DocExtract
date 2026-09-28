"""Baseline: RLS function, app-role grants, Procrastinate schema, organizations.

Revision ID: 0001
Revises:
Create Date: 2026-09-28
"""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from alembic import op

from docextract.db.migration_helpers import app_role, enable_tenant_rls, execute_sql_script
from docextract.db.rls import CURRENT_ORG_FUNCTION_SQL

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Bump together with a new revision that applies procrastinate/sql/migrations/* when upgrading
# Procrastinate (test_migrations.py fails if the installed version differs).
PROCRASTINATE_SCHEMA_VERSION = "3.10.0"
_SQL_DIR = Path(__file__).resolve().parents[1] / "sql"


def upgrade() -> None:
    role = app_role()

    op.execute(CURRENT_ORG_FUNCTION_SQL)

    # Procrastinate job queue (D-005): vendored schema of the pinned version.
    execute_sql_script(_SQL_DIR / f"procrastinate_{PROCRASTINATE_SCHEMA_VERSION}_schema.sql")

    op.create_table(
        "organizations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("slug", sa.String(length=63), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=True),
        sa.Column("settings", sa.dialects.postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("storage_config_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_organizations")),
        sa.UniqueConstraint("slug", name=op.f("uq_organizations_slug")),
    )
    enable_tenant_rls("organizations", org_column="id")

    # The app role gets DML only — no DDL, no ownership, no BYPASSRLS (D-003). Default privileges
    # cover objects created by later migrations (which run as this same admin role).
    op.execute(f'GRANT USAGE ON SCHEMA public TO "{role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO "{role}"')
    op.execute(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
    op.execute(f'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO "{role}"')
    op.execute(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO "{role}"')
    op.execute(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO "{role}"')
    op.execute(f'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO "{role}"')
    # The migration bookkeeping table is read-only for the app role (doctor reads it).
    op.execute(f'REVOKE INSERT, UPDATE, DELETE ON alembic_version FROM "{role}"')


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

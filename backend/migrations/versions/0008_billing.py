"""Billing (M8, ARCHITECTURE.md §7, §14; D-018, D-037): `plans` (platform data, read-only for the app role),
`organizations.plan_id` → plans + `plan_overrides`, `subscriptions` (tenant RLS), the append-only `credit_ledger`
(tenant RLS, no UPDATE/DELETE for the app role), `org_credit_locks` (tenant RLS), the `billing_events` idempotency
log (platform data), narrow SECURITY DEFINER lookups for webhooks and the scheduler's cross-tenant billing tasks,
plan-capped retention, and template test runs abandoned by their worker handed back to Python (their credits
must be released through the ledger).

Revision ID: 0008
Revises: 0007
Create Date: 2026-10-02
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

from docextract.db.migration_helpers import app_role, create_lookup_function, enable_tenant_rls

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def _org_fk(table: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["organization_id"],
        ["organizations.id"],
        name=op.f(f"fk_{table}_organization_id_organizations"),
        ondelete="CASCADE",
    )


def _definer(signature: str, returns: str, body: str, *, volatile: bool = False) -> None:
    role = app_role()
    op.execute(
        f"CREATE FUNCTION {signature} RETURNS {returns} LANGUAGE sql {'VOLATILE' if volatile else 'STABLE'} "
        f"SECURITY DEFINER SET search_path = pg_catalog, public AS $$ {body} $$"
    )
    op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION {signature} TO "{role}"')


def upgrade() -> None:
    role = app_role()

    op.create_table(
        "plans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("tier", sa.Integer(), nullable=False),
        sa.Column("monthly_price_usd", sa.Numeric(precision=10, scale=2), nullable=False),
        sa.Column("annual_price_usd", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("included_pages", sa.Integer(), nullable=False),
        sa.Column("topup_pages", sa.Integer(), nullable=True),
        sa.Column("topup_price_usd", sa.Numeric(precision=10, scale=2), nullable=True),
        sa.Column("features", postgresql.JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("limits", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("paddle_price_id", sa.String(length=64), nullable=True),
        sa.Column("paddle_annual_price_id", sa.String(length=64), nullable=True),
        sa.Column("paddle_topup_price_id", sa.String(length=64), nullable=True),
        sa.Column("self_serve", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_plans")),
        sa.UniqueConstraint("key", name=op.f("uq_plans_key")),
    )
    # Seeded by `docextract migrate` (admin role) from plans.yaml; the app only reads plans.
    op.execute(f'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON plans FROM "{role}"')

    op.add_column(
        "organizations",
        sa.Column("plan_overrides", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
    )
    op.create_foreign_key(op.f("fk_organizations_plan_id_plans"), "organizations", "plans", ["plan_id"], ["id"])

    op.create_table(
        "subscriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("plan_id", sa.Uuid(), nullable=False),
        sa.Column("scheduled_plan_id", sa.Uuid(), nullable=True),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("provider_subscription_id", sa.String(length=64), nullable=False),
        sa.Column("provider_customer_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("billing_interval", sa.String(length=8), nullable=False),
        sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_at_period_end", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("canceled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'trialing', 'past_due', 'paused', 'canceled')", name=op.f("ck_subscriptions_status")
        ),
        sa.CheckConstraint("billing_interval IN ('month', 'year')", name=op.f("ck_subscriptions_billing_interval")),
        _org_fk("subscriptions"),
        sa.ForeignKeyConstraint(["plan_id"], ["plans.id"], name=op.f("fk_subscriptions_plan_id_plans")),
        sa.ForeignKeyConstraint(
            ["scheduled_plan_id"], ["plans.id"], name=op.f("fk_subscriptions_scheduled_plan_id_plans")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscriptions")),
        sa.UniqueConstraint("provider", "provider_subscription_id", name="uq_subscriptions_provider_subscription"),
    )
    op.create_index("ix_subscriptions_organization_id_created_at", "subscriptions", ["organization_id", "created_at"])
    enable_tenant_rls("subscriptions")

    op.create_table(
        "credit_ledger",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        sa.Column("entry_type", sa.String(length=16), nullable=False),
        sa.Column("pages", sa.Integer(), nullable=False),
        sa.Column("lot_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("extraction_id", sa.Uuid(), nullable=True),
        sa.Column("run", sa.Integer(), nullable=True),
        sa.Column("template_test_id", sa.Uuid(), nullable=True),
        sa.Column("reference", sa.String(length=160), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "entry_type IN ('grant', 'topup', 'reserve', 'commit', 'release', 'adjust', 'expire')",
            name=op.f("ck_credit_ledger_entry_type"),
        ),
        sa.CheckConstraint(
            "entry_type NOT IN ('grant', 'topup') OR (pages > 0 AND lot_id IS NULL)", name=op.f("ck_credit_ledger_lot")
        ),
        _org_fk("credit_ledger"),
        sa.ForeignKeyConstraint(["lot_id"], ["credit_ledger.id"], name=op.f("fk_credit_ledger_lot_id_credit_ledger")),
        sa.ForeignKeyConstraint(
            ["extraction_id"],
            ["extractions.id"],
            name=op.f("fk_credit_ledger_extraction_id_extractions"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["template_test_id"],
            ["template_tests.id"],
            name=op.f("fk_credit_ledger_template_test_id_template_tests"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name=op.f("fk_credit_ledger_actor_user_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_credit_ledger")),
    )
    op.create_index("ix_credit_ledger_organization_id_created_at", "credit_ledger", ["organization_id", "created_at"])
    op.create_index("ix_credit_ledger_lot_id", "credit_ledger", ["lot_id"])
    op.create_index("ix_credit_ledger_extraction_id_run", "credit_ledger", ["extraction_id", "run"])
    op.create_index("ix_credit_ledger_template_test_id", "credit_ledger", ["template_test_id"])
    op.create_index(
        "uq_credit_ledger_lot_reference",
        "credit_ledger",
        ["organization_id", "reference"],
        unique=True,
        postgresql_where=sa.text("entry_type IN ('grant', 'topup')"),
    )
    enable_tenant_rls("credit_ledger")
    # Append-only (§14.4): corrections are new rows (`adjust`), never edits.
    op.execute(f'REVOKE UPDATE, DELETE, TRUNCATE ON credit_ledger FROM "{role}"')

    op.create_table(
        "org_credit_locks",
        sa.Column("organization_id", sa.Uuid(), nullable=False),
        _org_fk("org_credit_locks"),
        sa.PrimaryKeyConstraint("organization_id", name=op.f("pk_org_credit_locks")),
    )
    enable_tenant_rls("org_credit_locks")

    op.create_table(
        "billing_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("provider_event_id", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("org_ref", sa.String(length=64), nullable=True),
        sa.Column("detail", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("outcome IN ('processed', 'ignored', 'unmatched')", name=op.f("ck_billing_events_outcome")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_billing_events")),
        sa.UniqueConstraint("provider", "provider_event_id", name="uq_billing_events_provider_event"),
    )
    # Written once per event in the transaction that applies it; never changed.
    op.execute(f'REVOKE UPDATE, DELETE, TRUNCATE ON billing_events FROM "{role}"')

    # Webhooks name a provider subscription or customer before anyone knows the organization (D-004 pattern).
    create_lookup_function(
        "billing_subscription_org(p_provider text, p_subscription text)",
        "uuid",
        "SELECT organization_id FROM subscriptions WHERE provider = p_provider "
        "AND provider_subscription_id = p_subscription",
    )
    create_lookup_function(
        "billing_customer_org(p_provider text, p_customer text)",
        "uuid",
        "SELECT organization_id FROM subscriptions WHERE provider = p_provider AND provider_customer_id = p_customer "
        "ORDER BY created_at DESC LIMIT 1",
    )
    # The scheduler's cross-tenant billing tasks (grants, expiry, reconciliation) walk organizations by id and do
    # the work in each one's tenant transaction, like the retention purge.
    create_lookup_function(
        "billing_org_ids(p_after uuid, p_limit integer)",
        "SETOF uuid",
        "SELECT id FROM organizations WHERE p_after IS NULL OR id > p_after ORDER BY id LIMIT p_limit",
    )
    create_lookup_function(
        "billing_open_subscriptions(p_provider text)",
        "TABLE(organization_id uuid, provider_subscription_id text)",
        "SELECT organization_id, provider_subscription_id FROM subscriptions WHERE provider = p_provider "
        "AND status <> 'canceled' ORDER BY id",
    )
    # The nightly ledger check (§14.4): negative balances without an operator adjustment, and reservations that
    # were neither committed nor released in time. Counts per organization; no ledger content leaves.
    _definer(
        "credit_ledger_violations(p_reserved_before timestamptz)",
        "TABLE(organization_id uuid, kind text, count bigint)",
        "WITH balances AS (SELECT organization_id, sum(pages) AS balance, bool_or(entry_type = 'adjust') AS adjusted "
        "FROM credit_ledger GROUP BY organization_id) "
        "SELECT organization_id, 'negative_balance'::text, 1::bigint FROM balances WHERE balance < 0 AND NOT adjusted "
        "UNION ALL "
        "SELECT r.organization_id, 'unsettled_reservation'::text, count(*) FROM credit_ledger r "
        "WHERE r.entry_type = 'reserve' AND r.created_at < p_reserved_before AND NOT EXISTS ("
        "SELECT 1 FROM credit_ledger s WHERE s.organization_id = r.organization_id "
        "AND s.entry_type IN ('commit', 'release') AND ("
        "(r.template_test_id IS NOT NULL AND s.template_test_id = r.template_test_id) OR "
        "(r.template_test_id IS NULL AND s.template_test_id IS NULL AND s.extraction_id = r.extraction_id "
        "AND s.run IS NOT DISTINCT FROM r.run))) "
        "GROUP BY r.organization_id",
    )

    # Retention capped by the plan (§14.2: Free 7 days … Scale 180) when billing is on; `p_apply_plans` false keeps
    # the M6 behaviour. An override's `limits.retention_days` (even null: unlimited) replaces the plan's.
    op.execute("DROP FUNCTION retention_due_extractions(integer, timestamptz, integer)")
    _definer(
        "retention_due_extractions(p_default_days integer, p_now timestamptz, p_limit integer, p_apply_plans boolean)",
        "TABLE(organization_id uuid, extraction_id uuid)",
        "WITH policy AS ("
        "  SELECT o.id, CASE"
        "    WHEN NOT (o.settings ? 'retention_days') THEN p_default_days"
        "    WHEN jsonb_typeof(o.settings -> 'retention_days') = 'null' THEN NULL"
        "    WHEN jsonb_typeof(o.settings -> 'retention_days') = 'number'"
        "      THEN LEAST(3650, GREATEST(1, floor((o.settings ->> 'retention_days')::numeric)))::integer"
        "    ELSE p_default_days END AS days,"
        "  CASE WHEN NOT p_apply_plans THEN NULL"
        "    WHEN (o.plan_overrides -> 'limits') ? 'retention_days' THEN CASE"
        "      WHEN jsonb_typeof(o.plan_overrides -> 'limits' -> 'retention_days') = 'number'"
        "      THEN GREATEST(1, floor((o.plan_overrides -> 'limits' ->> 'retention_days')::numeric))::integer END"
        "    WHEN jsonb_typeof(p.limits -> 'retention_days') = 'number'"
        "      THEN GREATEST(1, floor((p.limits ->> 'retention_days')::numeric))::integer"
        "    END AS cap"
        "  FROM organizations o"
        "  LEFT JOIN plans p ON p.id = COALESCE(o.plan_id, (SELECT f.id FROM plans f WHERE f.key = 'free'))), "
        "effective AS (SELECT id, CASE WHEN cap IS NULL THEN days WHEN days IS NULL THEN cap "
        "  ELSE LEAST(days, cap) END AS days FROM policy) "
        "SELECT e.organization_id, e.id FROM extractions e JOIN effective p ON p.id = e.organization_id "
        "WHERE p.days IS NOT NULL AND e.purged_at IS NULL AND e.deleted_at IS NULL "
        "AND e.status NOT IN ('queued', 'processing') "
        "AND e.created_at < p_now - make_interval(days => p.days) "
        "ORDER BY e.id LIMIT p_limit",
    )

    # Test runs abandoned by their worker (unfinished two hours after they were queued) are now failed by Python,
    # which releases their reserved credits through the ledger; the purge only nulls finished runs' data.
    op.execute("DROP FUNCTION purge_template_test_data(timestamptz, timestamptz)")
    _definer(
        "purge_template_test_data(p_before timestamptz, p_now timestamptz)",
        "integer",
        "WITH purged AS (UPDATE template_tests SET definition = NULL, compiled_schema = NULL, data = NULL, "
        "validation = NULL, purged_at = p_now WHERE created_at < p_before AND purged_at IS NULL "
        "AND status NOT IN ('queued', 'processing') RETURNING 1) SELECT count(*)::integer FROM purged",
        volatile=True,
    )
    _definer(
        "abandoned_template_tests(p_queued_before timestamptz)",
        "TABLE(organization_id uuid, test_id uuid)",
        "SELECT organization_id, id FROM template_tests WHERE status IN ('queued', 'processing') "
        "AND created_at < p_queued_before ORDER BY id LIMIT 500",
    )


def downgrade() -> None:
    raise NotImplementedError("migrations are forward-only (ARCHITECTURE.md §19)")

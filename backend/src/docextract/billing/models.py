"""Billing tables (ARCHITECTURE.md §7, §14; D-018: core owns them, migration 0008).

- `plans` — platform data seeded from `plans.yaml` by `docextract migrate`; the app role only reads it.
- `subscriptions` — the provider's subscriptions mirrored from its webhooks (tenant RLS). One row per provider
  subscription; an organization's current one is its latest that isn't canceled.
- `credit_ledger` — append-only page credits (tenant RLS; the app role can't update or delete). Positive
  `grant` / `topup` / `adjust` rows are *lots*; every other row draws from or returns to a lot (`lot_id`), or
  stands alone (an overdraft). A lot's remaining pages = its pages + the pages of the rows pointing at it; the
  balance is what the unexpired lots have left plus the standalone rows.
- `org_credit_locks` — one row per organization, locked `FOR UPDATE` to serialize reservations (§14.4).
- `billing_events` — every provider webhook, once (`provider_event_id` unique): the idempotency log.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import ARRAY, CheckConstraint, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from docextract.db.base import Base, CreatedAt, UUIDv7PrimaryKey

ENTRY_TYPES = ("grant", "topup", "reserve", "commit", "release", "adjust", "expire")
LOT_TYPES = ("grant", "topup", "adjust")
SUBSCRIPTION_STATUSES = ("active", "trialing", "past_due", "paused", "canceled")


class Plan(UUIDv7PrimaryKey, Base):
    __tablename__ = "plans"

    key: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    tier: Mapped[int]
    monthly_price_usd: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    annual_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    included_pages: Mapped[int]
    topup_pages: Mapped[int | None]
    topup_price_usd: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    features: Mapped[list[str]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    limits: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    paddle_price_id: Mapped[str | None] = mapped_column(String(64))
    paddle_annual_price_id: Mapped[str | None] = mapped_column(String(64))
    paddle_topup_price_id: Mapped[str | None] = mapped_column(String(64))
    self_serve: Mapped[bool] = mapped_column(server_default=text("true"))
    active: Mapped[bool] = mapped_column(server_default=text("true"))
    updated_at: Mapped[datetime]


class Subscription(UUIDv7PrimaryKey, CreatedAt, Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'trialing', 'past_due', 'paused', 'canceled')",
            name="status",
        ),
        CheckConstraint("billing_interval IN ('month', 'year')", name="billing_interval"),
        UniqueConstraint("provider", "provider_subscription_id", name="uq_subscriptions_provider_subscription"),
        Index("ix_subscriptions_organization_id_created_at", "organization_id", "created_at"),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    plan_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("plans.id"))
    # A downgrade waiting for the next renewal (D-037): the provider already bills it, the plan stays until then.
    scheduled_plan_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("plans.id"))
    provider: Mapped[str] = mapped_column(String(16))
    provider_subscription_id: Mapped[str] = mapped_column(String(64))
    provider_customer_id: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16))
    billing_interval: Mapped[str] = mapped_column(String(8))
    current_period_start: Mapped[datetime | None]
    current_period_end: Mapped[datetime | None]
    cancel_at_period_end: Mapped[bool] = mapped_column(server_default=text("false"))
    canceled_at: Mapped[datetime | None]
    # The provider's own last-change time: older snapshots (out-of-order webhooks) are ignored.
    provider_updated_at: Mapped[datetime | None]
    updated_at: Mapped[datetime]
    # Add-ons on the subscription (M10): `byo_llm` — the organization brings its LLM keys, the price is discounted.
    addons: Mapped[list[str]] = mapped_column(ARRAY(String(32)), server_default=text("'{}'"))


class CreditEntry(UUIDv7PrimaryKey, Base):
    __tablename__ = "credit_ledger"
    __table_args__ = (
        CheckConstraint(
            "entry_type IN ('grant', 'topup', 'reserve', 'commit', 'release', 'adjust', 'expire')",
            name="entry_type",
        ),
        CheckConstraint("entry_type NOT IN ('grant', 'topup') OR (pages > 0 AND lot_id IS NULL)", name="lot"),
        Index("ix_credit_ledger_organization_id_created_at", "organization_id", "created_at"),
        Index("ix_credit_ledger_lot_id", "lot_id"),
        Index("ix_credit_ledger_extraction_id_run", "extraction_id", "run"),
        Index("ix_credit_ledger_template_test_id", "template_test_id"),
        Index(
            "uq_credit_ledger_lot_reference",
            "organization_id",
            "reference",
            unique=True,
            postgresql_where=text("entry_type IN ('grant', 'topup')"),
        ),
    )

    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    entry_type: Mapped[str] = mapped_column(String(16))
    pages: Mapped[int]
    lot_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("credit_ledger.id"))
    expires_at: Mapped[datetime | None]  # lots only; NULL = never
    extraction_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("extractions.id", ondelete="SET NULL"))
    run: Mapped[int | None]  # the extraction's run the pages were reserved for (D-033)
    template_test_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("template_tests.id", ondelete="SET NULL"))
    # Lots: the idempotency key of what created them (`sub:<id>:<period start>`, the top-up transaction id).
    reference: Mapped[str | None] = mapped_column(String(160))
    note: Mapped[str | None] = mapped_column(Text)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime]


class OrgCreditLock(Base):
    __tablename__ = "org_credit_locks"

    organization_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True
    )


class BillingEvent(UUIDv7PrimaryKey, CreatedAt, Base):
    """Platform data (no organization column: it is written before the event is matched to one)."""

    __tablename__ = "billing_events"
    __table_args__ = (
        UniqueConstraint("provider", "provider_event_id", name="uq_billing_events_provider_event"),
        CheckConstraint("outcome IN ('processed', 'ignored', 'unmatched')", name="outcome"),
    )

    provider: Mapped[str] = mapped_column(String(16))
    provider_event_id: Mapped[str] = mapped_column(String(64))
    type: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime | None]
    payload: Mapped[dict[str, Any]]
    outcome: Mapped[str] = mapped_column(String(16))
    org_ref: Mapped[str | None] = mapped_column(String(64))  # the organization it applied to (public id), if any
    detail: Mapped[str | None] = mapped_column(Text)
    processed_at: Mapped[datetime]

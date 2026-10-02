"""The payment provider interface (ARCHITECTURE.md §14.1) and what providers hand back to core.

A provider turns checkout, top-up, portal and plan-change requests into its own API calls, verifies and
normalizes its webhooks, and reads subscriptions back for the daily reconciliation. Everything it reports is a
`SubscriptionSnapshot` or a `TopupPurchase`; core mirrors them into `subscriptions` and the credit ledger
(`billing/mirror.py`) — the app never trusts a checkout redirect, only what the provider says.

Implementations: `PaddleBilling` (`ee/`, registered by the ee plugin in cloud mode) and `FakeBilling`
(`billing/fake.py`, development and E2E). Without billing there is no provider at all.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from docextract.billing.models import Plan
from docextract.billing.plans import Interval, PriceKind

SubscriptionStatus = Literal["active", "trialing", "past_due", "paused", "canceled"]


class BillingProviderError(Exception):
    """The provider refused or failed a request (shown to the user as 502 `billing_provider_error`)."""


class InvalidWebhookError(Exception):
    """A webhook whose signature (or shape) doesn't verify."""


@dataclass(frozen=True)
class SubscriptionSnapshot:
    provider_subscription_id: str
    provider_customer_id: str | None
    organization_id: uuid.UUID | None  # from the custom data the checkout carried, when the provider has it
    status: SubscriptionStatus
    price_id: str  # the recurring price that names the plan and interval
    current_period_start: datetime | None
    current_period_end: datetime | None
    cancel_at_period_end: bool
    canceled_at: datetime | None
    updated_at: datetime  # the provider's last change: older snapshots are ignored
    addons: frozenset[str] = frozenset()  # add-ons on the subscription (`byo_llm`, M10)


@dataclass(frozen=True)
class TopupPurchase:
    reference: str  # the provider's transaction id: one lot per purchase
    organization_id: uuid.UUID | None
    provider_customer_id: str | None
    price_id: str
    quantity: int
    purchased_at: datetime


@dataclass(frozen=True)
class WebhookEvent:
    event_id: str
    type: str
    occurred_at: datetime | None
    payload: dict[str, Any]
    subscription: SubscriptionSnapshot | None = None
    topup: TopupPurchase | None = None
    # A customer id seen in the event (links the organization for later events and the portal).
    customer_id: str | None = None
    organization_id: uuid.UUID | None = None


@dataclass(frozen=True)
class BillingCustomer:
    """The organization as the provider needs it."""

    org_id: uuid.UUID
    org_slug: str
    org_name: str
    email: str  # the member who buys (prefills checkout)
    customer_id: str | None = None
    subscription_id: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


class BillingProvider(Protocol):
    name: str

    def price_id(self, plan: Plan, kind: PriceKind) -> str | None:
        """The provider's price for buying `plan` monthly, annually, or its top-up pack; None: not for sale."""
        ...

    async def create_checkout(self, customer: BillingCustomer, price_id: str) -> str:
        """URL of a checkout that starts a subscription."""
        ...

    async def create_topup_checkout(self, customer: BillingCustomer, price_id: str, *, addons: frozenset[str]) -> str:
        """A top-up purchase; the subscription's add-ons (a discount) apply to it too."""
        ...

    def sells_addon(self, addon: str) -> bool:
        """Whether this provider is configured to sell the add-on (a discount exists for it)."""
        ...

    async def set_addon(self, subscription: SubscriptionSnapshot, addon: str, *, enabled: bool) -> SubscriptionSnapshot:
        """Turn an add-on on or off: the feature applies at once, the price from the next renewal."""
        ...

    async def portal_url(self, customer: BillingCustomer) -> str:
        """URL of the provider's customer portal (payment method, invoices)."""
        ...

    async def change_plan(
        self, subscription: SubscriptionSnapshot, price_id: str, *, upgrade: bool
    ) -> SubscriptionSnapshot:
        """Switch the subscription's price. Upgrades are charged prorated at once; downgrades are billed from
        the next renewal (D-037)."""
        ...

    async def cancel(self, subscription: SubscriptionSnapshot) -> SubscriptionSnapshot:
        """Cancel at the end of the current period."""
        ...

    async def resume(self, subscription: SubscriptionSnapshot) -> SubscriptionSnapshot:
        """Undo a scheduled cancellation."""
        ...

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        """Verify and normalize a webhook; raises InvalidWebhookError."""
        ...

    async def get_subscription(self, subscription_id: str) -> SubscriptionSnapshot | None:
        """None: the provider doesn't know it (reconciliation leaves the mirror alone)."""
        ...

    def list_subscriptions(self) -> AsyncIterator[SubscriptionSnapshot]:
        """Every subscription that isn't canceled (reconciliation)."""
        ...

    async def ping(self) -> None:
        """A cheap authenticated call (doctor)."""
        ...

    async def aclose(self) -> None: ...


def interval_of(kind: PriceKind) -> Interval:
    return "year" if kind == "year" else "month"

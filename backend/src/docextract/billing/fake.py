"""`FakeBilling` (`DOCEXTRACT_BILLING_PROVIDER=fake`, D-037): a payment provider for development and E2E tests,
refused in cloud mode like the Fake LLM provider. Plans, entitlements and the credit ledger work exactly as
in the cloud; only the payment is pretend.

Checkout and top-up URLs lead to a local confirmation page (`/billing/fake/checkout`, `billing/routes.py`)
carrying a signed, short-lived token; confirming it feeds a synthetic event through the same path Paddle's
webhooks take (`BillingService.process_event`). Plan changes, cancellations and resumptions answer at once
with the changed snapshot. There are no webhooks and nothing to reconcile.
"""

from __future__ import annotations

import secrets
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

from docextract import clock
from docextract.billing.ledger import add_months
from docextract.billing.models import Plan
from docextract.billing.plans import PriceKind
from docextract.billing.provider import (
    BillingCustomer,
    InvalidWebhookError,
    SubscriptionSnapshot,
    TopupPurchase,
    WebhookEvent,
)
from docextract.config import Settings
from docextract.security.tokens import Signer

CHECKOUT_PATH = "/billing/fake/checkout"
PORTAL_PATH = "/billing/fake/portal"
TOKEN_TTL = timedelta(minutes=30)


class FakeBilling:
    name = "fake"

    def __init__(self, settings: Settings) -> None:
        self.origin = settings.public_origin
        self.signer = Signer(settings.secret_key.get_secret_value(), "fake-billing")

    def price_id(self, plan: Plan, kind: PriceKind) -> str | None:
        if not plan.self_serve:
            return None
        if kind == "year" and plan.annual_price_usd is None:
            return None
        if kind == "topup" and not plan.topup_pages:
            return None
        return f"fake_{plan.key}_{kind}"

    def _url(self, path: str, payload: dict[str, Any]) -> str:
        return f"{self.origin}{path}?{urlencode({'token': self.signer.sign(payload, TOKEN_TTL)})}"

    async def create_checkout(self, customer: BillingCustomer, price_id: str) -> str:
        return self._url(CHECKOUT_PATH, {"org": str(customer.org_id), "slug": customer.org_slug, "price": price_id})

    async def create_topup_checkout(self, customer: BillingCustomer, price_id: str, *, addons: frozenset[str]) -> str:
        return await self.create_checkout(customer, price_id)

    def sells_addon(self, addon: str) -> bool:
        return True

    async def set_addon(self, subscription: SubscriptionSnapshot, addon: str, *, enabled: bool) -> SubscriptionSnapshot:
        addons = subscription.addons | {addon} if enabled else subscription.addons - {addon}
        return replace(subscription, addons=frozenset(addons), updated_at=clock.utcnow())

    async def portal_url(self, customer: BillingCustomer) -> str:
        return self._url(PORTAL_PATH, {"org": str(customer.org_id), "slug": customer.org_slug})

    def read_token(self, token: str) -> dict[str, Any]:
        return self.signer.unsign(token)

    def purchase(self, org_id: uuid.UUID, price_id: str) -> WebhookEvent:
        """The event a confirmed checkout produces: a new subscription, or a top-up."""
        now = clock.utcnow()
        customer = f"fctm_{org_id.hex[:20]}"
        event_id = f"fevt_{secrets.token_hex(12)}"
        if price_id.endswith("_topup"):
            purchase = TopupPurchase(
                reference=f"ftxn_{secrets.token_hex(12)}",
                organization_id=org_id,
                provider_customer_id=customer,
                price_id=price_id,
                quantity=1,
                purchased_at=now,
            )
            return WebhookEvent(event_id, "transaction.completed", now, {"price_id": price_id}, topup=purchase)
        months = 12 if price_id.endswith("_year") else 1
        snapshot = SubscriptionSnapshot(
            provider_subscription_id=f"fsub_{secrets.token_hex(12)}",
            provider_customer_id=customer,
            organization_id=org_id,
            status="active",
            price_id=price_id,
            current_period_start=now,
            current_period_end=add_months(now, months),
            cancel_at_period_end=False,
            canceled_at=None,
            updated_at=now,
        )
        return WebhookEvent(event_id, "subscription.created", now, {"price_id": price_id}, subscription=snapshot)

    async def change_plan(
        self, subscription: SubscriptionSnapshot, price_id: str, *, upgrade: bool
    ) -> SubscriptionSnapshot:
        return replace(subscription, price_id=price_id, updated_at=clock.utcnow())

    async def cancel(self, subscription: SubscriptionSnapshot) -> SubscriptionSnapshot:
        return replace(subscription, cancel_at_period_end=True, updated_at=clock.utcnow())

    async def resume(self, subscription: SubscriptionSnapshot) -> SubscriptionSnapshot:
        return replace(subscription, cancel_at_period_end=False, updated_at=clock.utcnow())

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        raise InvalidWebhookError("the fake billing provider sends no webhooks")

    async def get_subscription(self, subscription_id: str) -> SubscriptionSnapshot | None:
        return None

    async def list_subscriptions(self) -> AsyncIterator[SubscriptionSnapshot]:
        return
        yield  # an empty async generator

    async def ping(self) -> None:
        return None

    async def aclose(self) -> None:
        return None

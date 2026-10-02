"""`PaddleBilling`: core's `BillingProvider` over the Paddle Billing API (§14.1, D-037).

- Checkout and top-ups create a transaction (`POST /transactions`) for the price with the organization in
  `custom_data` (and the customer, once known); the browser goes to our checkout page (`/billing/checkout`,
  `checkout.py`), whose Paddle.js opens the payment form for `_ptxn` — in Paddle, set that page as the default
  payment link and approve its domain.
- Plan changes `PATCH /subscriptions/{id}`: upgrades `prorated_immediately` (charged now, refused if the payment
  fails), downgrades `full_next_billing_period` (billed from the next renewal, nothing refunded).
- Cancellation `POST /subscriptions/{id}/cancel` at the next billing period; resuming removes the scheduled change.
- The portal is a customer portal session (`POST /customers/{id}/portal-sessions`).
- The BYO-LLM add-on (M10) is a Paddle discount (`DOCEXTRACT_PADDLE_DISCOUNT_BYO_LLM`) on the subscription from the
  next billing period (`PATCH /subscriptions/{id}` `discount`), and on top-up transactions while it is active.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from typing import Any
from urllib.parse import urlencode

import httpx

from docextract.billing.models import Plan
from docextract.billing.plans import PriceKind
from docextract.billing.provider import (
    BillingCustomer,
    BillingProviderError,
    InvalidWebhookError,
    SubscriptionSnapshot,
    WebhookEvent,
)
from docextract.config import Settings
from docextract.ids import encode_public_id
from docextract_ee.billing_paddle import webhooks
from docextract_ee.billing_paddle.client import PaddleClient

CHECKOUT_PATH = "/billing/checkout"
OPEN_STATUSES = "active,trialing,past_due,paused"


class PaddleBilling:
    name = "paddle"

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        assert settings.paddle_api_key is not None
        assert settings.paddle_webhook_secret is not None
        self.client = PaddleClient(
            settings.paddle_api_key.get_secret_value(), settings.paddle_environment, transport=transport
        )
        self.webhook_secret = settings.paddle_webhook_secret.get_secret_value()
        self.origin = settings.public_origin
        # Paddle discount id → the add-on it is.
        self.addon_discounts: dict[str, str] = (
            {settings.paddle_discount_byo_llm: "byo_llm"} if settings.paddle_discount_byo_llm else {}
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> PaddleBilling:
        return cls(settings)

    def price_id(self, plan: Plan, kind: PriceKind) -> str | None:
        if kind == "year":
            return plan.paddle_annual_price_id
        if kind == "topup":
            return plan.paddle_topup_price_id
        return plan.paddle_price_id

    def _discount_for(self, addon: str) -> str | None:
        return next((discount for discount, key in self.addon_discounts.items() if key == addon), None)

    async def _transaction(self, customer: BillingCustomer, price_id: str, discount_id: str | None = None) -> str:
        body: dict[str, Any] = {
            "items": [{"price_id": price_id, "quantity": 1}],
            "custom_data": {"organization_id": encode_public_id("org", customer.org_id)},
        }
        if customer.customer_id:
            body["customer_id"] = customer.customer_id
        if discount_id:
            body["discount_id"] = discount_id
        transaction = await self.client.data("POST", "/transactions", json=body)
        if not isinstance(transaction.get("id"), str):
            raise BillingProviderError("Paddle returned a transaction without an id")
        query = urlencode({"_ptxn": transaction["id"], "org": customer.org_slug})
        return f"{self.origin}{CHECKOUT_PATH}?{query}"

    async def create_checkout(self, customer: BillingCustomer, price_id: str) -> str:
        return await self._transaction(customer, price_id)

    async def create_topup_checkout(self, customer: BillingCustomer, price_id: str, *, addons: frozenset[str]) -> str:
        discount = next((self._discount_for(addon) for addon in sorted(addons) if self._discount_for(addon)), None)
        return await self._transaction(customer, price_id, discount)

    def sells_addon(self, addon: str) -> bool:
        return self._discount_for(addon) is not None

    async def set_addon(self, subscription: SubscriptionSnapshot, addon: str, *, enabled: bool) -> SubscriptionSnapshot:
        discount = self._discount_for(addon)
        if discount is None:
            raise BillingProviderError(f"no Paddle discount is configured for the add-on {addon!r}")
        entity = await self.client.data(
            "PATCH",
            f"/subscriptions/{subscription.provider_subscription_id}",
            json={"discount": {"id": discount, "effective_from": "next_billing_period"} if enabled else None},
        )
        return self._snapshot(entity)

    async def portal_url(self, customer: BillingCustomer) -> str:
        body = {"subscription_ids": [customer.subscription_id]} if customer.subscription_id else {}
        session = await self.client.data("POST", f"/customers/{customer.customer_id}/portal-sessions", json=body)
        url = ((session.get("urls") or {}).get("general") or {}).get("overview")
        if not isinstance(url, str):
            raise BillingProviderError("Paddle returned no portal URL")
        return url

    def _snapshot(self, entity: Mapping[str, Any]) -> SubscriptionSnapshot:
        try:
            return webhooks.subscription_snapshot(entity, self.addon_discounts)
        except InvalidWebhookError as exc:
            raise BillingProviderError(f"unexpected subscription from Paddle: {exc}") from exc

    async def change_plan(
        self, subscription: SubscriptionSnapshot, price_id: str, *, upgrade: bool
    ) -> SubscriptionSnapshot:
        entity = await self.client.data(
            "PATCH",
            f"/subscriptions/{subscription.provider_subscription_id}",
            json={
                "items": [{"price_id": price_id, "quantity": 1}],
                "proration_billing_mode": "prorated_immediately" if upgrade else "full_next_billing_period",
                "on_payment_failure": "prevent_change",
            },
        )
        return self._snapshot(entity)

    async def cancel(self, subscription: SubscriptionSnapshot) -> SubscriptionSnapshot:
        entity = await self.client.data(
            "POST",
            f"/subscriptions/{subscription.provider_subscription_id}/cancel",
            json={"effective_from": "next_billing_period"},
        )
        return self._snapshot(entity)

    async def resume(self, subscription: SubscriptionSnapshot) -> SubscriptionSnapshot:
        entity = await self.client.data(
            "PATCH", f"/subscriptions/{subscription.provider_subscription_id}", json={"scheduled_change": None}
        )
        return self._snapshot(entity)

    def parse_webhook(self, headers: Mapping[str, str], body: bytes) -> WebhookEvent:
        return webhooks.parse(self.webhook_secret, headers, body, self.addon_discounts)

    async def get_subscription(self, subscription_id: str) -> SubscriptionSnapshot | None:
        try:
            entity = await self.client.data("GET", f"/subscriptions/{subscription_id}")
        except BillingProviderError as exc:
            if str(exc).startswith(("not_found", "entity_not_found", "http_404")):
                return None
            raise
        return self._snapshot(entity)

    async def list_subscriptions(self) -> AsyncIterator[SubscriptionSnapshot]:
        async for entity in self.client.paginate("/subscriptions", {"status": OPEN_STATUSES, "per_page": 200}):
            try:
                yield webhooks.subscription_snapshot(entity, self.addon_discounts)
            except InvalidWebhookError:
                continue

    async def ping(self) -> None:
        await self.client.request("GET", "/event-types")

    async def aclose(self) -> None:
        await self.client.aclose()

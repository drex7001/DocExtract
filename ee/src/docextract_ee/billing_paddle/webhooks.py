"""Paddle webhooks: signature verification and normalization into core's events (§14.1).

`Paddle-Signature: ts=<unix seconds>;h1=<hex>` — HMAC-SHA256 with the notification destination's secret over
`<ts>:<raw body>`; during a secret rotation several `h1` values are sent and any may match. Timestamps more than
`TOLERANCE_S` away are refused; duplicates are harmless anyway (events are applied once, by `event_id`).

Normalization: `subscription.*` events carry the subscription entity → `SubscriptionSnapshot`;
`transaction.completed` without a subscription is a one-off purchase → `TopupPurchase` (core decides whether
its price is a top-up pack). The organization travels in `custom_data.organization_id` (`org_…`), set when
the checkout's transaction was created; Paddle copies a transaction's custom data to the subscription it creates.
"""

from __future__ import annotations

import hashlib
import hmac
import time
import uuid
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from docextract import clock, jsonutil
from docextract.billing.provider import InvalidWebhookError, SubscriptionSnapshot, TopupPurchase, WebhookEvent
from docextract.ids import InvalidPublicIdError, decode_public_id

SIGNATURE_HEADER = "paddle-signature"
TOLERANCE_S = 300
_STATUSES = {"active", "trialing", "past_due", "paused", "canceled"}


def sign(secret: str, body: bytes, timestamp: int) -> str:
    """The header value Paddle would send (tests, the reference vector in docs-site/billing.md)."""
    digest = hmac.new(secret.encode(), f"{timestamp}:".encode() + body, hashlib.sha256).hexdigest()
    return f"ts={timestamp};h1={digest}"


def verify(secret: str, headers: Mapping[str, str], body: bytes, *, now: float | None = None) -> None:
    header = headers.get(SIGNATURE_HEADER) or headers.get("Paddle-Signature")
    if not header:
        raise InvalidWebhookError("missing Paddle-Signature header")
    timestamp: int | None = None
    signatures: list[str] = []
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key == "ts" and value.isdigit():
            timestamp = int(value)
        elif key == "h1" and value:
            signatures.append(value)
    if timestamp is None or not signatures:
        raise InvalidWebhookError("malformed Paddle-Signature header")
    if abs((now if now is not None else time.time()) - timestamp) > TOLERANCE_S:
        raise InvalidWebhookError("Paddle-Signature timestamp outside the tolerance")
    expected = hmac.new(secret.encode(), f"{timestamp}:".encode() + body, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise InvalidWebhookError("Paddle-Signature does not match")


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _org(custom_data: object) -> uuid.UUID | None:
    if not isinstance(custom_data, dict):
        return None
    value = custom_data.get("organization_id")
    if not isinstance(value, str):
        return None
    try:
        return decode_public_id("org", value)
    except InvalidPublicIdError:
        return None


def _price_ids(entity: Mapping[str, Any]) -> list[str]:
    found = []
    for item in entity.get("items") or []:
        if not isinstance(item, dict):
            continue
        price: dict[str, Any] = item["price"] if isinstance(item.get("price"), dict) else {}
        price_id = price.get("id") or item.get("price_id")
        if isinstance(price_id, str):
            found.append(price_id)
    return found


def _addons(entity: Mapping[str, Any], addon_discounts: Mapping[str, str]) -> frozenset[str]:
    """The add-ons a subscription carries: its discount, when it is one of ours (current or starting next period)."""
    discount = entity.get("discount")
    if isinstance(discount, dict) and isinstance(discount.get("id"), str) and discount["id"] in addon_discounts:
        return frozenset({addon_discounts[discount["id"]]})
    return frozenset()


def subscription_snapshot(
    entity: Mapping[str, Any], addon_discounts: Mapping[str, str] | None = None
) -> SubscriptionSnapshot:
    prices = _price_ids(entity)
    status = entity.get("status")
    if not isinstance(entity.get("id"), str) or not prices or status not in _STATUSES:
        raise InvalidWebhookError("subscription without id, items or a known status")
    period = entity.get("current_billing_period") or {}
    scheduled = entity.get("scheduled_change") or {}
    updated = _time(entity.get("updated_at")) or _time(entity.get("created_at"))
    if updated is None:
        raise InvalidWebhookError("subscription without updated_at")
    return SubscriptionSnapshot(
        provider_subscription_id=entity["id"],
        provider_customer_id=entity.get("customer_id") if isinstance(entity.get("customer_id"), str) else None,
        organization_id=_org(entity.get("custom_data")),
        status=status,
        price_id=prices[0],
        current_period_start=_time(period.get("starts_at")) if isinstance(period, dict) else None,
        current_period_end=_time(period.get("ends_at")) if isinstance(period, dict) else None,
        cancel_at_period_end=isinstance(scheduled, dict) and scheduled.get("action") == "cancel",
        canceled_at=_time(entity.get("canceled_at")),
        updated_at=updated,
        addons=_addons(entity, addon_discounts or {}),
    )


def parse(
    secret: str, headers: Mapping[str, str], body: bytes, addon_discounts: Mapping[str, str] | None = None
) -> WebhookEvent:
    verify(secret, headers, body)
    try:
        payload = jsonutil.loads(body)
    except ValueError:
        raise InvalidWebhookError("body is not JSON") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("event_id"), str):
        raise InvalidWebhookError("not a Paddle event")
    event_type = str(payload.get("event_type") or "")
    data: dict[str, Any] = payload["data"] if isinstance(payload.get("data"), dict) else {}
    occurred = _time(payload.get("occurred_at"))
    customer = data.get("customer_id") if isinstance(data.get("customer_id"), str) else None
    org_id = _org(data.get("custom_data"))
    event = WebhookEvent(
        payload["event_id"], event_type, occurred, payload, customer_id=customer, organization_id=org_id
    )
    if event_type.startswith("subscription."):
        return WebhookEvent(
            event.event_id,
            event_type,
            occurred,
            payload,
            subscription=subscription_snapshot(data, addon_discounts),
            customer_id=customer,
            organization_id=org_id,
        )
    if event_type == "transaction.completed" and not data.get("subscription_id"):
        prices = _price_ids(data)
        if prices and isinstance(data.get("id"), str):
            quantity = next((item.get("quantity") for item in data.get("items") or [] if isinstance(item, dict)), 1)
            purchase = TopupPurchase(
                reference=data["id"],
                organization_id=org_id,
                provider_customer_id=customer,
                price_id=prices[0],
                quantity=quantity if isinstance(quantity, int) and quantity > 0 else 1,
                purchased_at=_time(data.get("billed_at")) or occurred or clock.utcnow(),
            )
            return WebhookEvent(
                event.event_id,
                event_type,
                occurred,
                payload,
                topup=purchase,
                customer_id=customer,
                organization_id=org_id,
            )
    return event

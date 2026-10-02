"""Paddle Billing adapter (M8, §14.1, D-037): signature verification against a fixed vector, webhook normalization,
the API calls the provider makes (mocked HTTP), and a cloud-mode app processing a signed webhook once."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from docextract.billing.provider import BillingCustomer, BillingProviderError, InvalidWebhookError
from docextract.config import Settings
from docextract.ids import encode_public_id
from docextract.plugins import PluginRegistry
from docextract_ee.billing_paddle import webhooks
from docextract_ee.billing_paddle.checkout import page_csp
from docextract_ee.billing_paddle.provider import PaddleBilling
from docextract_ee.plugin import register

SECRET = "pdl_ntfset_01h_test_secret"
DISCOUNT = "dsc_01byollm"
ORG = uuid.UUID("01920000-0000-7000-8000-000000000001")


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql+asyncpg://app:x@localhost/db",
        "secret_key": SecretStr("ee-test-secret-key-0123456789abcdef"),
        "encryption_master_key": SecretStr("ee-test-master-key-0123456789abcdef"),
        "deployment_mode": "cloud",
        "billing_provider": "paddle",
        "paddle_api_key": SecretStr("pdl_sdbx_apikey_test"),
        "paddle_webhook_secret": SecretStr(SECRET),
        "paddle_client_token": "test_client_token",
        "public_base_url": "https://app.example.com",
        "paddle_discount_byo_llm": DISCOUNT,
    }
    values.update(overrides)
    return Settings(**values)


def subscription_entity(**changes: Any) -> dict[str, Any]:
    entity: dict[str, Any] = {
        "id": "sub_01hv8x29kz0t586xy6zn1a62ny",
        "status": "active",
        "customer_id": "ctm_01hv6y1jedq4p1n0yqn5ba3ky4",
        "custom_data": {"organization_id": encode_public_id("org", ORG)},
        "created_at": "2026-10-01T10:00:00.000Z",
        "updated_at": "2026-10-01T10:00:05.123Z",
        "canceled_at": None,
        "current_billing_period": {"starts_at": "2026-10-01T10:00:00Z", "ends_at": "2026-11-01T10:00:00Z"},
        "billing_cycle": {"frequency": 1, "interval": "month"},
        "scheduled_change": None,
        "items": [{"status": "active", "quantity": 1, "price": {"id": "pri_starter_month", "product_id": "pro_1"}}],
    }
    entity.update(changes)
    return entity


# ---- signatures ---------------------------------------------------------------------------------------


def test_signature_vector() -> None:
    body = b'{"event_id":"evt_1","event_type":"subscription.created","data":{}}'
    assert webhooks.sign(SECRET, body, 1700000000) == (
        "ts=1700000000;h1=" + __import__("hmac").new(SECRET.encode(), b"1700000000:" + body, "sha256").hexdigest()
    )
    webhooks.verify(SECRET, {"paddle-signature": webhooks.sign(SECRET, body, 1700000000)}, body, now=1700000010)


@pytest.mark.parametrize(
    ("make_header", "reason"),
    [
        (lambda body: "", "missing"),
        (lambda body: "ts=abc;h1=00", "malformed"),
        (lambda body: webhooks.sign(SECRET, body, 1700000000 - 600), "tolerance"),
        (lambda body: webhooks.sign("pdl_ntfset_other", body, 1700000000), "does not match"),
        (lambda body: webhooks.sign(SECRET, body + b" ", 1700000000), "does not match"),
    ],
)
def test_bad_signatures_are_refused(make_header: Callable[[bytes], str], reason: str) -> None:
    body = b'{"event_id":"evt_1"}'
    with pytest.raises(InvalidWebhookError, match=reason):
        webhooks.verify(SECRET, {"paddle-signature": make_header(body)}, body, now=1700000000)


def test_any_signature_of_a_rotation_matches() -> None:
    body = b"{}"
    good = webhooks.sign(SECRET, body, 1700000000).split(";")[1]
    header = f"ts=1700000000;h1={'0' * 64};{good}"
    webhooks.verify(SECRET, {"Paddle-Signature": header}, body, now=1700000000)


# ---- normalization -------------------------------------------------------------------------------------


def _signed(payload: dict[str, Any]) -> tuple[dict[str, str], bytes]:
    body = json.dumps(payload).encode()
    return {"paddle-signature": webhooks.sign(SECRET, body, int(time.time()))}, body


def test_subscription_events_become_snapshots() -> None:
    entity = subscription_entity(
        scheduled_change={"action": "cancel", "effective_at": "2026-11-01T10:00:00Z", "resume_at": None}
    )
    headers, body = _signed(
        {
            "event_id": "evt_01",
            "event_type": "subscription.updated",
            "occurred_at": "2026-10-02T00:00:00Z",
            "data": entity,
        }
    )
    event = webhooks.parse(SECRET, headers, body)
    snapshot = event.subscription
    assert snapshot is not None
    assert event.topup is None
    assert (snapshot.provider_subscription_id, snapshot.status, snapshot.price_id) == (
        "sub_01hv8x29kz0t586xy6zn1a62ny",
        "active",
        "pri_starter_month",
    )
    assert snapshot.organization_id == ORG
    assert snapshot.cancel_at_period_end is True
    assert snapshot.current_period_end is not None
    assert snapshot.current_period_end.isoformat() == "2026-11-01T10:00:00+00:00"
    assert snapshot.updated_at.microsecond == 123000


def test_one_off_transactions_become_purchases() -> None:
    data = {
        "id": "txn_01topup",
        "status": "completed",
        "customer_id": "ctm_1",
        "subscription_id": None,
        "custom_data": {"organization_id": encode_public_id("org", ORG)},
        "billed_at": "2026-10-02T12:00:00Z",
        "items": [{"price": {"id": "pri_starter_topup"}, "quantity": 2}],
    }
    headers, body = _signed({"event_id": "evt_02", "event_type": "transaction.completed", "data": data})
    purchase = webhooks.parse(SECRET, headers, body).topup
    assert purchase is not None
    assert (purchase.reference, purchase.price_id, purchase.quantity, purchase.organization_id) == (
        "txn_01topup",
        "pri_starter_topup",
        2,
        ORG,
    )
    # A subscription's own charge, and unrelated events, carry nothing to apply.
    renewal = {**data, "subscription_id": "sub_1"}
    headers, body = _signed({"event_id": "evt_03", "event_type": "transaction.completed", "data": renewal})
    assert webhooks.parse(SECRET, headers, body).topup is None
    headers, body = _signed({"event_id": "evt_04", "event_type": "customer.created", "data": {"id": "ctm_1"}})
    event = webhooks.parse(SECRET, headers, body)
    assert (event.subscription, event.topup, event.customer_id) == (None, None, None)


# ---- the API calls -------------------------------------------------------------------------------------


class Recorder:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self.respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def body(self, index: int = -1) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads(self.requests[index].content)
        return loaded


def _provider(respond: Callable[[httpx.Request], httpx.Response]) -> tuple[PaddleBilling, Recorder]:
    recorder = Recorder(respond)
    return PaddleBilling(_settings(), transport=httpx.MockTransport(recorder)), recorder


CUSTOMER = BillingCustomer(org_id=ORG, org_slug="acme", org_name="Acme", email="o@example.com")


async def test_checkout_creates_a_transaction() -> None:
    provider, calls = _provider(
        lambda request: httpx.Response(201, json={"data": {"id": "txn_01abc", "status": "ready"}})
    )
    url = await provider.create_checkout(CUSTOMER, "pri_starter_month")
    assert url == "https://app.example.com/billing/checkout?_ptxn=txn_01abc&org=acme"
    request = calls.requests[0]
    assert (request.method, str(request.url)) == ("POST", "https://sandbox-api.paddle.com/transactions")
    assert request.headers["Authorization"] == "Bearer pdl_sdbx_apikey_test"
    assert request.headers["Paddle-Version"] == "1"
    assert calls.body() == {
        "items": [{"price_id": "pri_starter_month", "quantity": 1}],
        "custom_data": {"organization_id": encode_public_id("org", ORG)},
    }
    known = BillingCustomer(org_id=ORG, org_slug="acme", org_name="Acme", email="o@example.com", customer_id="ctm_9")
    await provider.create_topup_checkout(known, "pri_starter_topup", addons=frozenset())
    assert calls.body()["customer_id"] == "ctm_9"
    assert "discount_id" not in calls.body()
    # With the BYO-LLM add-on active, top-ups carry its discount too.
    await provider.create_topup_checkout(known, "pri_starter_topup", addons=frozenset({"byo_llm"}))
    assert calls.body()["discount_id"] == DISCOUNT
    await provider.aclose()


async def test_the_byo_llm_addon_is_a_subscription_discount() -> None:
    provider, calls = _provider(
        lambda request: httpx.Response(
            200, json={"data": subscription_entity(discount={"id": DISCOUNT, "starts_at": "2026-11-01T10:00:00Z"})}
        )
    )
    assert provider.sells_addon("byo_llm")
    current = webhooks.subscription_snapshot(subscription_entity())
    assert current.addons == frozenset()
    turned_on = await provider.set_addon(current, "byo_llm", enabled=True)
    assert calls.body() == {"discount": {"id": DISCOUNT, "effective_from": "next_billing_period"}}
    assert turned_on.addons == {"byo_llm"}
    await provider.set_addon(turned_on, "byo_llm", enabled=False)
    assert calls.body() == {"discount": None}
    # Webhooks report it too; another discount is no add-on.
    assert webhooks.subscription_snapshot(subscription_entity(discount={"id": DISCOUNT}), {DISCOUNT: "byo_llm"}).addons
    assert not webhooks.subscription_snapshot(
        subscription_entity(discount={"id": "dsc_other"}), {DISCOUNT: "byo_llm"}
    ).addons
    unconfigured = PaddleBilling(_settings(paddle_discount_byo_llm=None))
    assert not unconfigured.sells_addon("byo_llm")
    with pytest.raises(BillingProviderError):
        await unconfigured.set_addon(current, "byo_llm", enabled=True)
    await provider.aclose()
    await unconfigured.aclose()


async def test_plan_changes_cancellation_and_portal() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/portal-sessions"):
            return httpx.Response(
                201, json={"data": {"urls": {"general": {"overview": "https://customer-portal.paddle.com/x"}}}}
            )
        return httpx.Response(200, json={"data": subscription_entity()})

    provider, calls = _provider(respond)
    current = webhooks.subscription_snapshot(subscription_entity())
    await provider.change_plan(current, "pri_growth_month", upgrade=True)
    assert (calls.requests[-1].method, calls.requests[-1].url.path) == (
        "PATCH",
        f"/subscriptions/{current.provider_subscription_id}",
    )
    assert calls.body() == {
        "items": [{"price_id": "pri_growth_month", "quantity": 1}],
        "proration_billing_mode": "prorated_immediately",
        "on_payment_failure": "prevent_change",
    }
    await provider.change_plan(current, "pri_free_month", upgrade=False)
    assert calls.body()["proration_billing_mode"] == "full_next_billing_period"
    await provider.cancel(current)
    assert calls.requests[-1].url.path.endswith("/cancel")
    assert calls.body() == {"effective_from": "next_billing_period"}
    await provider.resume(current)
    assert calls.body() == {"scheduled_change": None}
    customer = BillingCustomer(ORG, "acme", "Acme", "o@example.com", customer_id="ctm_1", subscription_id="sub_1")
    assert await provider.portal_url(customer) == "https://customer-portal.paddle.com/x"
    assert calls.requests[-1].url.path == "/customers/ctm_1/portal-sessions"
    assert calls.body() == {"subscription_ids": ["sub_1"]}


async def test_errors_and_reads() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/subscriptions/sub_gone":
            return httpx.Response(404, json={"error": {"code": "not_found", "detail": "Entity not found"}})
        if request.url.path == "/transactions":
            return httpx.Response(
                400, json={"error": {"code": "transaction_price_not_found", "detail": "Unknown price"}}
            )
        if request.url.params.get("after") == "sub_2":
            return httpx.Response(
                200, json={"data": [subscription_entity(id="sub_3")], "meta": {"pagination": {"has_more": False}}}
            )
        return httpx.Response(
            200,
            json={
                "data": [subscription_entity(id="sub_1"), {"id": "broken"}, subscription_entity(id="sub_2")],
                "meta": {
                    "pagination": {"has_more": True, "next": "https://sandbox-api.paddle.com/subscriptions?after=sub_2"}
                },
            },
        )

    provider, calls = _provider(respond)
    with pytest.raises(BillingProviderError, match="transaction_price_not_found: Unknown price"):
        await provider.create_checkout(CUSTOMER, "pri_nope")
    assert await provider.get_subscription("sub_gone") is None
    listed = [snapshot.provider_subscription_id async for snapshot in provider.list_subscriptions()]
    assert listed == ["sub_1", "sub_2", "sub_3"]
    assert calls.requests[-2].url.params["status"] == "active,trialing,past_due,paused"

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    unreachable, _ = _provider(down)
    with pytest.raises(BillingProviderError, match="unreachable"):
        await unreachable.ping()


# ---- registration and the checkout page ----------------------------------------------------------------


def test_paddle_registers_only_in_cloud_mode() -> None:
    cloud = PluginRegistry(settings=_settings())
    register(cloud)
    assert "paddle" in cloud.billing_providers
    checkout = {route.path for router in cloud.routers for route in router.routes}  # type: ignore[attr-defined]
    assert "/billing/checkout" in checkout
    selfhost = PluginRegistry(
        settings=_settings(deployment_mode="selfhost", billing_provider="none", paddle_api_key=None)
    )
    register(selfhost)
    assert selfhost.billing_providers == {}
    paths = {route.path for router in selfhost.routers for route in router.routes}  # type: ignore[attr-defined]
    assert "/billing/checkout" not in paths  # SAML and SCIM are always registered; each checks its feature


def test_paddle_needs_cloud_mode_and_its_keys() -> None:
    with pytest.raises(ValueError, match="DEPLOYMENT_MODE=cloud"):
        _settings(deployment_mode="selfhost")
    with pytest.raises(ValueError, match="PADDLE_WEBHOOK_SECRET"):
        _settings(paddle_webhook_secret=None)


def test_the_checkout_page_csp_allows_paddle_only() -> None:
    csp = page_csp("abc")
    assert "script-src 'self' 'nonce-abc' https://cdn.paddle.com" in csp
    assert "frame-src https://buy.paddle.com https://sandbox-buy.paddle.com" in csp
    assert "unsafe-eval" not in csp

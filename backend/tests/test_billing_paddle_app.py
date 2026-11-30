"""A cloud-mode app with Paddle billing (ee/, loaded through the plugin entry point): signed webhooks are applied
once, unsigned ones refused, and the checkout page loads Paddle.js under its own CSP. Skipped in the community
build (ee/ deleted). The signature is computed here from Paddle's documented scheme, not with ee's code."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from docextract import clock
from docextract.billing.plans import load_plans, sync_plans
from docextract.db.engine import Database
from docextract.ids import encode_public_id

from . import billingutil
from .authutil import API, ClientFactory
from .dashboardutil import make_world

pytest.importorskip("docextract_ee")

SECRET = "pdl_ntfset_app_test_secret"
PRICES = {
    "DOCEXTRACT_PADDLE_PRICE_STARTER_MONTHLY": "pri_app_starter_month",
    "DOCEXTRACT_PADDLE_PRICE_STARTER_TOPUP": "pri_app_starter_topup",
}
PADDLE = {
    "deployment_mode": "cloud",
    "billing_provider": "paddle",
    "paddle_api_key": SecretStr("pdl_sdbx_apikey_app"),
    "paddle_webhook_secret": SecretStr(SECRET),
    "paddle_client_token": "test_tok_app",
}


@pytest.fixture
async def priced_plans(admin_db: Database) -> AsyncIterator[None]:
    await sync_plans(admin_db, load_plans(environ=PRICES))
    yield
    await sync_plans(admin_db, load_plans(environ={}))


def _signed(payload: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(payload).encode()
    ts = int(time.time())
    digest = hmac.new(SECRET.encode(), f"{ts}:".encode() + body, hashlib.sha256).hexdigest()
    return body, {"Paddle-Signature": f"ts={ts};h1={digest}", "Content-Type": "application/json"}


def _subscription(org_id: uuid.UUID) -> dict[str, Any]:
    starts_at = clock.utcnow()
    occurred_at = starts_at.isoformat()
    return {
        "event_id": f"evt_{uuid.uuid4().hex}",
        "event_type": "subscription.created",
        "occurred_at": occurred_at,
        "data": {
            "id": f"sub_{uuid.uuid4().hex[:20]}",
            "status": "active",
            "customer_id": "ctm_app",
            "custom_data": {"organization_id": encode_public_id("org", org_id)},
            "updated_at": occurred_at,
            "current_billing_period": {
                "starts_at": occurred_at,
                "ends_at": (starts_at + timedelta(days=30)).isoformat(),
            },
            "scheduled_change": None,
            "items": [{"quantity": 1, "price": {"id": "pri_app_starter_month"}}],
        },
    }


async def test_paddle_webhooks_apply_once(
    make_client: ClientFactory, admin_db: Database, app_db: Database, priced_plans: None
) -> None:
    world = await make_world(make_client, admin_db, role="owner", **PADDLE)
    assert (await world.client.get(f"{API}/meta")).json()["billing"] == {"enabled": True, "provider": "paddle"}
    body, headers = _signed(_subscription(world.org.id))
    first = await world.client.post("/billing/webhooks/paddle", content=body, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json() == {"received": True, "outcome": "processed"}
    again = await world.client.post("/billing/webhooks/paddle", content=body, headers=headers)
    assert again.json()["outcome"] == "duplicate"
    billing = await billingutil.state(world)
    assert (billing["plan"]["plan"], billing["credits"]["balance"]) == ("starter", 1000)
    assert [plan["key"] for plan in billing["plans"] if plan["monthly"]] == ["starter"]

    forged = await world.client.post(
        "/billing/webhooks/paddle", content=body, headers={**headers, "Paddle-Signature": "ts=1;h1=00"}
    )
    assert (forged.status_code, forged.json()["error"]["code"]) == (400, "invalid_signature")
    assert (await world.client.post("/billing/webhooks/fake", content=body, headers=headers)).status_code == 404


async def test_the_checkout_page_loads_paddle(make_client: ClientFactory, admin_db: Database) -> None:
    world = await make_world(make_client, admin_db, role="owner", **PADDLE)
    page = await world.client.get(f"/billing/checkout?_ptxn=txn_01&org={world.org.slug}")
    assert page.status_code == 200
    assert 'src="https://cdn.paddle.com/paddle/v2/paddle.js"' in page.text
    assert 'data-token="test_tok_app"' in page.text
    assert 'data-environment="sandbox"' in page.text
    assert f'data-org="{world.org.slug}"' in page.text
    csp = page.headers["Content-Security-Policy"]
    assert "https://cdn.paddle.com" in csp
    assert "'nonce-" in csp
    hostile = await world.client.get('/billing/checkout?_ptxn=txn_01&org="><script>')
    assert 'data-org=""' in hostile.text


async def test_doctor_wants_paddle_prices(migrated_database: str) -> None:
    from docextract import doctor
    from docextract.plugins import load_plugins

    from .conftest import make_settings

    settings = make_settings(**PADDLE)
    results = {result.name: result for result in await doctor.run_doctor(settings, load_plugins(settings))}
    assert results["billing"].status is doctor.Status.FAIL
    assert results["billing"].message == "self-serve plans without a monthly price: growth, scale, starter"
    assert "DOCEXTRACT_PADDLE_PRICE_" in (results["billing"].hint or "")

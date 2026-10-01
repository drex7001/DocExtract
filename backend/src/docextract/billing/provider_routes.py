"""Billing routes outside `/api/internal` and `/v1`: the provider's webhook endpoint (`POST
/billing/webhooks/<provider>`, verified by the provider's signature — no session, no API key) and the fake
provider's local checkout and portal pages (development only, D-037). Not part of either OpenAPI spec.
"""

from __future__ import annotations

import html
import uuid
from decimal import Decimal

from fastapi import APIRouter, Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from docextract.billing import ledger
from docextract.billing.fake import FakeBilling
from docextract.billing.models import Plan
from docextract.billing.plans import PriceKind, load_catalog
from docextract.billing.provider import InvalidWebhookError
from docextract.billing.service import BillingService
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.logs import get_logger
from docextract.responses import DecimalJSONResponse
from docextract.security.tokens import BadSignatureError

log = get_logger("docextract.billing")

router = APIRouter(prefix="/billing", include_in_schema=False)

MAX_WEBHOOK_BYTES = 1_000_000
# The fake pages are plain HTML with inline styles and a form posting back to themselves.
_PAGE_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"


@router.post("/webhooks/{provider}")
async def billing_webhook(provider: str, request: Request) -> Response:
    billing: BillingService = request.app.state.billing
    if billing.provider is None or billing.provider.name != provider:
        raise APIError(404, "not_found", "Not found.")
    body = await request.body()
    if len(body) > MAX_WEBHOOK_BYTES:
        raise APIError(413, "invalid_request", "Payload too large.")
    try:
        event = billing.provider.parse_webhook(request.headers, body)
    except InvalidWebhookError as exc:
        log.warning("billing_webhook_rejected", provider=provider, reason=str(exc))
        raise APIError(400, "invalid_signature", "The webhook signature does not verify.") from None
    outcome = await billing.process_event(request.app.state.db, event)
    return DecimalJSONResponse({"received": True, "outcome": outcome})


# ---- the fake provider's pages ------------------------------------------------------------------------


def _fake(request: Request) -> FakeBilling:
    billing: BillingService = request.app.state.billing
    if not isinstance(billing.provider, FakeBilling):
        raise APIError(404, "not_found", "Not found.")
    return billing.provider


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
body {{ font: 15px/1.5 system-ui, sans-serif; background: #f6f6f7; color: #18181b; margin: 0; }}
main {{ max-width: 28rem; margin: 10vh auto; background: #fff; border: 1px solid #e4e4e7; border-radius: 12px;
  padding: 2rem; }}
h1 {{ font-size: 1.25rem; margin: 0 0 .25rem; }}
.note {{ color: #71717a; font-size: .875rem; }}
.price {{ font-size: 1.75rem; font-weight: 600; margin: 1rem 0; }}
button, a.button {{ font: inherit; border-radius: 8px; padding: .5rem 1rem; border: 1px solid #18181b;
  background: #18181b; color: #fff; cursor: pointer; text-decoration: none; display: inline-block; }}
a.secondary {{ background: #fff; color: #18181b; border-color: #d4d4d8; }}
.actions {{ display: flex; gap: .5rem; margin-top: 1.5rem; }}
@media (prefers-color-scheme: dark) {{
  body {{ background: #09090b; color: #fafafa; }} main {{ background: #18181b; border-color: #27272a; }}
  button, a.button {{ background: #fafafa; color: #09090b; border-color: #fafafa; }}
  a.secondary {{ background: transparent; color: #fafafa; border-color: #3f3f46; }}
}}
</style></head><body><main>{body}</main></body></html>"""
    return HTMLResponse(document, status_code=status, headers={"Content-Security-Policy": _PAGE_CSP})


def _billing_url(slug: str, outcome: str | None = None) -> str:
    return f"/o/{slug}/billing" + (f"?checkout={outcome}" if outcome else "")


def _describe(plan: Plan, price_id: str) -> tuple[str, Decimal, str]:
    if price_id.endswith("_topup"):
        return f"{plan.topup_pages:,} extra pages", plan.topup_price_usd or Decimal(0), "once"
    if price_id.endswith("_year"):
        return f"{plan.name} plan", plan.annual_price_usd or Decimal(0), "per year"
    return f"{plan.name} plan", plan.monthly_price_usd, "per month"


async def _token(request: Request, fake: FakeBilling, token: str) -> tuple[uuid.UUID, str, str, Plan | None]:
    """The organization, slug and price of a fake checkout or portal link (the portal names no price)."""
    try:
        data = fake.read_token(token)
        org_id, slug, price_id = uuid.UUID(data["org"]), str(data["slug"]), str(data.get("price", ""))
    except (BadSignatureError, KeyError, ValueError):
        raise APIError(400, "invalid_token", "This checkout link is invalid or expired.") from None
    if not price_id:
        return org_id, slug, price_id, None
    db: Database = request.app.state.db
    async with tenant_session(db, org_id) as session:
        catalog = await load_catalog(session)
    kinds: tuple[PriceKind, ...] = ("month", "year", "topup")
    plan = next((p for p in catalog.plans for kind in kinds if fake.price_id(p, kind) == price_id), None)
    if plan is None:
        raise APIError(400, "invalid_token", "This checkout link names an unknown price.")
    return org_id, slug, price_id, plan


async def _priced(request: Request, fake: FakeBilling, token: str) -> tuple[uuid.UUID, str, str, Plan]:
    org_id, slug, price_id, plan = await _token(request, fake, token)
    if plan is None:
        raise APIError(400, "invalid_token", "This checkout link names no price.")
    return org_id, slug, price_id, plan


@router.get("/fake/checkout")
async def fake_checkout(request: Request, token: str = "") -> HTMLResponse:
    fake = _fake(request)
    _, slug, price_id, plan = await _priced(request, fake, token)
    item, price, per = _describe(plan, price_id)
    return _page(
        "Fake checkout",
        f"""<p class="note">Development billing — no payment is taken.</p>
<h1>{html.escape(item)}</h1>
<p class="price">${price:,} <span class="note">{per}</span></p>
<form method="post"><input type="hidden" name="token" value="{html.escape(token)}">
<div class="actions"><button type="submit">Pay ${price:,}</button>
<a class="button secondary" href="{html.escape(_billing_url(slug, "canceled"))}">Cancel</a></div></form>""",
    )


@router.post("/fake/checkout")
async def fake_checkout_confirm(request: Request) -> Response:
    fake = _fake(request)
    form = await request.form()
    token = form.get("token")
    org_id, slug, price_id, _ = await _priced(request, fake, token if isinstance(token, str) else "")
    db: Database = request.app.state.db
    if not price_id.endswith("_topup"):
        async with tenant_session(db, org_id) as session:
            if await ledger.current_subscription(session, org_id) is not None:  # paid twice
                return RedirectResponse(_billing_url(slug, "duplicate"), status_code=303)
    billing: BillingService = request.app.state.billing
    await billing.process_event(db, fake.purchase(org_id, price_id))
    request.app.state.entitlements_cache.forget(org_id)
    return RedirectResponse(_billing_url(slug, "success"), status_code=303)


@router.get("/fake/portal")
async def fake_portal(request: Request, token: str = "") -> HTMLResponse:
    fake = _fake(request)
    _, slug, _, _ = await _token(request, fake, token)
    return _page(
        "Fake billing portal",
        f"""<p class="note">Development billing</p><h1>Billing portal</h1>
<p>In the cloud this is the payment provider's portal: payment method, invoices and receipts. The fake provider
keeps none of those.</p>
<div class="actions"><a class="button" href="{html.escape(_billing_url(slug))}">Back to billing</a></div>""",
    )

"""The checkout page (`GET /billing/checkout?_ptxn=txn_…&org=<slug>`, D-037): a small page of its own that loads
Paddle.js, which opens the payment form for the transaction in `_ptxn`. It has its own Content-Security-Policy
(Paddle's script and frames); the dashboard's strict one stays as it is. After a payment it returns to the
organization's Billing page — the plan itself changes only when Paddle's webhook arrives.
"""

from __future__ import annotations

import html
import re
import secrets

from fastapi import APIRouter, Request
from starlette.responses import HTMLResponse

from docextract.config import Settings

router = APIRouter(prefix="/billing", include_in_schema=False)

PADDLE_JS = "https://cdn.paddle.com/paddle/v2/paddle.js"
_SLUG = re.compile(r"^[a-z0-9-]{1,63}$")


def page_csp(nonce: str) -> str:
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src 'self' 'nonce-{nonce}' https://cdn.paddle.com",
            "frame-src https://buy.paddle.com https://sandbox-buy.paddle.com",
            "connect-src 'self' https://*.paddle.com",
            "img-src 'self' data: https://*.paddle.com",
            "style-src 'self' 'unsafe-inline' https://cdn.paddle.com",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


_SCRIPT = """
const body = document.body.dataset;
const params = new URLSearchParams(window.location.search);
const back = "/o/" + body.org + "/billing";
if (body.environment === "sandbox") { Paddle.Environment.set("sandbox"); }
Paddle.Initialize({
  token: body.token,
  checkout: { settings: { displayMode: "overlay", successUrl: window.location.origin + back + "?checkout=success" } },
  eventCallback: function (event) {
    if (event.name === "checkout.closed") { window.location.href = back + "?checkout=canceled"; }
  },
});
if (!params.get("_ptxn")) { window.location.href = back; }
"""


@router.get("/checkout")
async def checkout_page(request: Request, org: str = "") -> HTMLResponse:
    settings: Settings = request.app.state.settings
    slug = org if _SLUG.match(org) else ""
    nonce = secrets.token_urlsafe(16)
    document = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Checkout · DocExtract</title>
<style>body {{ font: 15px/1.5 system-ui, sans-serif; margin: 0; display: grid; place-items: center; min-height: 100vh;
color: #52525b; }}</style>
<script src="{PADDLE_JS}" nonce="{nonce}"></script>
</head>
<body data-token="{html.escape(settings.paddle_client_token or "")}" data-environment="{settings.paddle_environment}"
data-org="{html.escape(slug)}">
<p>Opening the secure checkout…</p>
<script nonce="{nonce}">{_SCRIPT}</script>
</body></html>"""
    return HTMLResponse(document, headers={"Content-Security-Policy": page_csp(nonce), "Cache-Control": "no-store"})

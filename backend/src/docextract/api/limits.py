"""Public API rate limits (Appendix A.3, D-014, D-026).

Per organization, per minute: every `/v1` request counts against the org bucket (120), uploads also
against the upload bucket (30); `GET /v1/extractions/{id}` counts only against its own larger polling
bucket (600), so clients waiting on `Retry-After: 3` don't starve their other calls. Requests without a
valid API key count against the client IP (20). Limits come from settings; with billing a plan (or an operator
override) may set `requests_per_min` / `uploads_per_min` instead.

The most restrictive bucket of a request is reported in `RateLimit-Limit`, `RateLimit-Remaining` and
`RateLimit-Reset` on every `/v1` response, errors included (`RateLimitHeadersMiddleware`).
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import Request
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from docextract.auth.deps import client_ip
from docextract.billing.entitlements import EntitlementsCache
from docextract.config import Settings
from docextract.errors import APIError
from docextract.ratelimit import RateLimiter, RateLimitResult

Bucket = Literal["default", "upload", "poll"]
WINDOW_S = 60
_STATE_KEY = "rate_limit"


def _record(request: Request, result: RateLimitResult) -> None:
    current: RateLimitResult | None = getattr(request.state, _STATE_KEY, None)
    if current is None or result.remaining < current.remaining or not result.allowed:
        setattr(request.state, _STATE_KEY, result)


def _too_many(result: RateLimitResult) -> APIError:
    return APIError(
        429,
        "rate_limited",
        "Rate limit exceeded. Retry after the number of seconds in the Retry-After header.",
        headers={"Retry-After": str(max(result.reset_after_s, 1))},
    )


async def enforce_org_limits(request: Request, org_id: uuid.UUID, bucket: Bucket) -> None:
    settings: Settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.rate_limiter
    per_min, uploads = settings.rate_limit_org_per_min, settings.rate_limit_uploads_per_min
    if settings.billing_enabled and bucket != "poll":
        cache: EntitlementsCache = request.app.state.entitlements_cache
        ent = await cache.get(request.app.state.db, settings, org_id)
        per_min = ent.limit("requests_per_min") or per_min
        uploads = ent.limit("uploads_per_min") or uploads
    if bucket == "poll":
        checks = [("poll", settings.rate_limit_poll_per_min)]
    elif bucket == "upload":
        checks = [("all", per_min), ("upload", uploads)]
    else:
        checks = [("all", per_min)]
    for name, limit in checks:
        result = await limiter.hit(f"v1:{name}:{org_id}", limit=limit, window_s=WINDOW_S)
        _record(request, result)
        if not result.allowed:
            raise _too_many(result)


async def enforce_unauthenticated_limit(request: Request) -> None:
    settings: Settings = request.app.state.settings
    limiter: RateLimiter = request.app.state.rate_limiter
    result = await limiter.hit(
        f"ip:v1:{client_ip(request) or 'unknown'}",
        limit=settings.rate_limit_unauthenticated_per_min,
        window_s=WINDOW_S,
    )
    _record(request, result)
    if not result.allowed:
        raise _too_many(result)


class RateLimitHeadersMiddleware:
    """Adds `RateLimit-*` headers to `/v1` responses from the result the dependencies recorded."""

    def __init__(self, app: ASGIApp, *, prefix: str) -> None:
        self.app = app
        self.prefix = prefix

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path: str = scope.get("path", "")
        if scope["type"] != "http" or not (path == self.prefix or path.startswith(self.prefix + "/")):
            await self.app(scope, receive, send)
            return
        state = scope.setdefault("state", {})

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                result = state.get(_STATE_KEY)
                if isinstance(result, RateLimitResult):
                    headers = MutableHeaders(scope=message)
                    headers["RateLimit-Limit"] = str(result.limit)
                    headers["RateLimit-Remaining"] = str(result.remaining)
                    headers["RateLimit-Reset"] = str(result.reset_after_s)
            await send(message)

        await self.app(scope, receive, send_with_headers)

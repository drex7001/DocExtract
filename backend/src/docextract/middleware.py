"""Pure-ASGI middleware: request context (X-Request-Id, access log, last-resort 500) and security headers.

Pure ASGI (not BaseHTTPMiddleware) so streaming uploads and responses pass through untouched.
"""

from __future__ import annotations

import time
from collections.abc import Sequence

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from docextract.errors import error_body
from docextract.ids import new_request_id
from docextract.logs import get_logger
from docextract.requestctx import request_id_var
from docextract.responses import DecimalJSONResponse

log = get_logger("docextract.http")

_QUIET_PATHS = frozenset({"/healthz", "/readyz"})


def content_security_policy(extra_img_src: Sequence[str] = ()) -> str:
    """The SPA's CSP. `extra_img_src`: object-storage origins that signed page images come from."""
    return "; ".join(
        [
            "default-src 'self'",
            "script-src 'self'",
            # Radix UI (shadcn) injects <style> elements at runtime; scripts stay strict.
            "style-src 'self' 'unsafe-inline'",
            " ".join(["img-src 'self' data: blob:", *extra_img_src]),
            "font-src 'self' data:",
            "connect-src 'self'",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ]
    )


CONTENT_SECURITY_POLICY = content_security_policy()


class RequestContextMiddleware:
    """Assigns a request id to every HTTP request, echoes it in `X-Request-Id`, writes the access
    log line, and turns unhandled exceptions into an Appendix A.2 `internal_error` response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = new_request_id()
        token = request_id_var.set(request_id)
        structlog.contextvars.bind_contextvars(request_id=request_id)
        scope.setdefault("state", {})["request_id"] = request_id
        started = time.perf_counter()
        response_status: int | None = None

        async def send_with_request_id(message: Message) -> None:
            nonlocal response_status
            if message["type"] == "http.response.start":
                response_status = message["status"]
                MutableHeaders(scope=message)["X-Request-Id"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            log.exception("unhandled_exception", method=scope["method"], path=scope["path"])
            if response_status is not None:
                raise  # headers already sent; nothing sensible left to write
            response = DecimalJSONResponse(error_body("internal_error", "Internal server error."), status_code=500)
            await response(scope, receive, send_with_request_id)
        finally:
            duration_ms = round((time.perf_counter() - started) * 1000, 1)
            log_method = log.debug if scope["path"] in _QUIET_PATHS else log.info
            log_method(
                "http_request",
                method=scope["method"],
                path=scope["path"],
                status=response_status,
                duration_ms=duration_ms,
            )
            structlog.contextvars.unbind_contextvars("request_id")
            request_id_var.reset(token)


class SecurityHeadersMiddleware:
    """Adds baseline security headers (ARCHITECTURE.md §17) to every HTTP response."""

    def __init__(self, app: ASGIApp, *, hsts: bool, csp: str = CONTENT_SECURITY_POLICY) -> None:
        self.app = app
        self.headers = {
            "Content-Security-Policy": csp,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "strict-origin-when-cross-origin",
            "Cross-Origin-Opener-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        }
        if hsts:
            self.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in self.headers.items():
                    headers.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, send_with_headers)

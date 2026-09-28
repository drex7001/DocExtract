"""CSRF protection for the internal dashboard API (ARCHITECTURE.md §6.1).

Every state-changing `/api/internal` request must send `X-CSRF-Token` equal to the `__Host-dx_csrf`
cookie (double submit). With a session cookie present, the token must also be the HMAC of that
session (`csrf_token_for_session`), so a planted cookie can't be paired with a victim's session.
Custom headers can't be sent cross-origin without CORS (which is not enabled), and browsers that
send `Sec-Fetch-Site: cross-site` are rejected outright.
"""

from __future__ import annotations

import hmac

from fastapi import Request

from docextract.auth.sessions import CSRF_COOKIE, SESSION_COOKIE, csrf_token_for_session
from docextract.config import Settings
from docextract.errors import APIError

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "X-CSRF-Token"


def _fail() -> APIError:
    return APIError(403, "csrf_failed", "Missing or invalid CSRF token. Reload the page and try again.")


async def csrf_protect(request: Request) -> None:
    if request.method not in UNSAFE_METHODS:
        return
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise _fail()
    header = request.headers.get(CSRF_HEADER)
    cookie = request.cookies.get(CSRF_COOKIE)
    if not header or not cookie or not hmac.compare_digest(header.encode(), cookie.encode()):
        raise _fail()
    session_token = request.cookies.get(SESSION_COOKIE)
    if session_token:
        settings: Settings = request.app.state.settings
        if not hmac.compare_digest(header.encode(), csrf_token_for_session(settings, session_token).encode()):
            raise _fail()

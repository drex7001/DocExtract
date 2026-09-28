"""CSRF on the internal API (ARCHITECTURE.md §6.1): every state-changing `/api/internal` route rejects
requests without a valid token — enumerated from the app, so routes added later are covered too."""

from __future__ import annotations

import re

import httpx
import pytest
from fastapi.routing import iter_route_contexts

from docextract.app import create_app
from docextract.auth.csrf import UNSAFE_METHODS
from docextract.db.engine import Database

from .authutil import API, ClientFactory, browser, login, signed_in
from .conftest import make_settings


def _unsafe_internal_routes() -> list[tuple[str, str]]:
    app = create_app(make_settings())
    routes = []
    for route in iter_route_contexts(app.routes):
        if not (route.path or "").startswith(API):
            continue
        for method in sorted(set(route.methods or ()) & UNSAFE_METHODS):
            routes.append((method, re.sub(r"\{[^}]+\}", "x", route.path)))
    return routes


UNSAFE_ROUTES = _unsafe_internal_routes()


def test_route_enumeration_is_not_vacuous() -> None:
    assert len(UNSAFE_ROUTES) >= 15
    assert ("POST", f"{API}/auth/login") in UNSAFE_ROUTES


@pytest.mark.parametrize(("method", "path"), UNSAFE_ROUTES)
async def test_every_unsafe_internal_route_requires_the_token(
    make_client: ClientFactory, admin_db: Database, method: str, path: str
) -> None:
    anonymous = await make_client()
    response = await anonymous.request(method, path, json={})
    assert response.status_code == 403, (method, path, response.text)
    assert response.json()["error"]["code"] == "csrf_failed"

    client, _ = await signed_in(make_client, admin_db)
    response = await client.request(method, path, json={}, headers={"X-CSRF-Token": ""})
    assert response.status_code == 403, (method, path, response.text)
    assert response.json()["error"]["code"] == "csrf_failed"


async def test_token_must_match_the_cookie_and_the_session(make_client: ClientFactory, admin_db: Database) -> None:
    alice, _ = await signed_in(make_client, admin_db)
    mallory, _ = await signed_in(make_client, admin_db)
    mallory_token = mallory.cookies.get("__Host-dx_csrf")
    assert mallory_token

    # A token from another session, even with a matching planted cookie, is refused.
    alice.cookies.set("__Host-dx_csrf", mallory_token, domain="testserver")
    response = await alice.patch(f"{API}/me", json={"name": "x"}, headers={"X-CSRF-Token": mallory_token})
    assert response.json()["error"]["code"] == "csrf_failed"


async def test_anonymous_double_submit(make_client: ClientFactory) -> None:
    client = await browser(make_client)
    token = client.cookies.get("__Host-dx_csrf")
    body = {"email": "nobody@example.com", "password": "whatever-password"}
    mismatch = await client.post(f"{API}/auth/login", json=body, headers={"X-CSRF-Token": "forged"})
    assert mismatch.json()["error"]["code"] == "csrf_failed"
    ok = await client.post(f"{API}/auth/login", json=body, headers={"X-CSRF-Token": token or ""})
    assert ok.json()["error"]["code"] == "invalid_credentials"  # past CSRF


async def test_cross_site_requests_are_refused_even_with_a_token(
    make_client: ClientFactory, admin_db: Database
) -> None:
    client, _ = await signed_in(make_client, admin_db)
    response = await client.patch(f"{API}/me", json={"name": "x"}, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.json()["error"]["code"] == "csrf_failed"
    same_origin = await client.patch(f"{API}/me", json={"name": "x"}, headers={"Sec-Fetch-Site": "same-origin"})
    assert same_origin.status_code == 200


async def test_safe_methods_need_no_token(make_client: ClientFactory, admin_db: Database) -> None:
    client, _ = await signed_in(make_client, admin_db)
    response = await client.get(f"{API}/me", headers={"X-CSRF-Token": ""})
    assert response.status_code == 200


async def test_public_api_is_not_subject_to_csrf(make_client: ClientFactory) -> None:
    client: httpx.AsyncClient = await make_client()
    response = await client.post("/v1/extractions")  # API-key routes use no cookies (M3 adds the route)
    assert response.json()["error"]["code"] != "csrf_failed"


async def test_login_rotates_the_csrf_token(make_client: ClientFactory, admin_db: Database) -> None:
    from .authutil import create_user

    user = await create_user(admin_db)
    client = await browser(make_client)
    anonymous_token = client.cookies.get("__Host-dx_csrf")
    await login(client, user.email)
    assert client.cookies.get("__Host-dx_csrf") != anonymous_token

"""Accounts over the internal API: registration, email verification, login, throttling, password
reset, logout, sessions and their cookies (ARCHITECTURE.md §6.1, §17)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from http.cookies import SimpleCookie

import httpx
import pytest
from sqlalchemy import func, select

from docextract.app import create_app
from docextract.audit.models import AuditLogEntry
from docextract.auth.disposable import is_disposable
from docextract.auth.models import User, UserSession
from docextract.db.engine import Database

from .authutil import (
    API,
    PASSWORD,
    ClientFactory,
    browser,
    create_user,
    freeze_clock,
    login,
    mailbox,
    signed_in,
    unique_email,
)
from .conftest import make_settings


def _cookie(response: httpx.Response, name: str) -> SimpleCookie:
    for header in response.headers.get_list("set-cookie"):
        if header.startswith(f"{name}="):
            jar = SimpleCookie()
            jar.load(header)
            return jar
    raise AssertionError(f"{name} not set; got {response.headers.get_list('set-cookie')}")


def _flags(response: httpx.Response, name: str) -> str:
    return next(h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}=")).lower()


def _without_request_id(response: httpx.Response) -> object:
    body = response.json()
    body.get("error", {}).pop("request_id", None)
    return body


async def _user_count(admin_db: Database, email: str) -> int:
    async with admin_db.sessionmaker() as session:
        return int((await session.execute(select(func.count()).where(User.email == email))).scalar_one())


async def test_anonymous_session_state_issues_a_csrf_cookie(make_client: ClientFactory) -> None:
    client = await make_client()
    response = await client.get(f"{API}/auth/session")
    assert response.status_code == 200
    assert response.json()["user"] is None
    flags = _flags(response, "__Host-dx_csrf")
    assert "secure" in flags
    assert "path=/" in flags
    assert "samesite=lax" in flags
    assert "httponly" not in flags  # the SPA reads it
    assert "domain=" not in flags
    assert response.json()["csrf_token"] == _cookie(response, "__Host-dx_csrf")["__Host-dx_csrf"].value


async def test_register_verify_login_flow_and_session_cookie_flags(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = mailbox(monkeypatch)
    client = await browser(make_client)
    email = unique_email("Ada").upper()  # normalized to lower case

    response = await client.post(
        f"{API}/auth/register", json={"name": "Ada Lovelace", "email": email, "password": PASSWORD}
    )
    assert response.status_code == 202
    assert response.json() == {"status": "accepted"}

    blocked = await login(client, email)
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "email_not_verified"

    token = await box.token_for(email.lower(), "/verify-email")
    assert (await client.post(f"{API}/auth/verify-email", json={"token": token})).json() == {"status": "ok"}
    reused = await client.post(f"{API}/auth/verify-email", json={"token": token})
    assert reused.status_code == 400
    assert reused.json()["error"]["code"] == "invalid_token"

    response = await login(client, email)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "ok"
    assert body["user"]["email"] == email.lower()
    assert body["user"]["id"].startswith("usr_")
    assert body["user"]["email_verified"] is True

    flags = _flags(response, "__Host-dx_session")
    for flag in ("secure", "httponly", "samesite=lax", "path=/", "max-age=2592000"):
        assert flag in flags, flags
    assert "domain=" not in flags

    me = await client.get(f"{API}/me")
    assert me.status_code == 200
    assert me.json()["name"] == "Ada Lovelace"


async def test_registering_an_existing_email_looks_identical_and_sends_a_notice(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = mailbox(monkeypatch)
    user = await create_user(admin_db)
    client = await browser(make_client)
    new = await client.post(f"{API}/auth/register", json={"name": "N", "email": unique_email(), "password": PASSWORD})
    existing = await client.post(f"{API}/auth/register", json={"name": "N", "email": user.email, "password": PASSWORD})
    assert (new.status_code, new.json()) == (existing.status_code, existing.json())
    assert await _user_count(admin_db, user.email) == 1
    notice = await box.last_to(user.email)
    assert "already exists" in notice.text


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"name": "N", "email": "not-an-email", "password": PASSWORD}, "invalid_email"),
        ({"name": "N", "email": "a@example.com", "password": "short"}, "weak_password"),
        ({"name": "", "email": "a@example.com", "password": PASSWORD}, "invalid_request"),
    ],
)
async def test_register_validation(make_client: ClientFactory, payload: dict[str, str], code: str) -> None:
    client = await browser(make_client)
    response = await client.post(f"{API}/auth/register", json=payload)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code


async def test_login_failures_do_not_reveal_whether_the_account_exists(
    make_client: ClientFactory, admin_db: Database
) -> None:
    user = await create_user(admin_db)
    client = await browser(make_client)
    wrong_password = await login(client, user.email, "wrong password!!")
    unknown = await login(client, unique_email(), "wrong password!!")
    assert wrong_password.status_code == unknown.status_code == 401
    assert _without_request_id(wrong_password) == _without_request_id(unknown)
    assert wrong_password.json()["error"]["code"] == "invalid_credentials"


async def test_login_throttled_per_account_after_ten_failures(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    user = await create_user(admin_db)
    for _ in range(10):
        client = await browser(make_client)  # fresh IPs: this is the per-account limit
        assert (await login(client, user.email, "wrong password!!")).status_code == 401
    client = await browser(make_client)
    throttled = await login(client, user.email)  # even the right password
    assert throttled.status_code == 429
    assert throttled.json()["error"]["code"] == "rate_limited"
    assert int(throttled.headers["Retry-After"]) > 0


async def test_unauthenticated_auth_routes_limited_per_ip(
    make_client: ClientFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    freeze_clock(monkeypatch)  # a fixed-window boundary mid-test would reset the counter
    client = await browser(make_client)
    statuses = [
        (await client.post(f"{API}/auth/password/forgot", json={"email": unique_email()})).status_code
        for _ in range(21)
    ]
    assert statuses[:20] == [202] * 20
    assert statuses[20] == 429


async def test_password_reset_flow_revokes_sessions(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = mailbox(monkeypatch)
    signed_in_client, user = await signed_in(make_client, admin_db)
    client = await browser(make_client)

    unknown = await client.post(f"{API}/auth/password/forgot", json={"email": unique_email()})
    known = await client.post(f"{API}/auth/password/forgot", json={"email": user.email})
    assert (unknown.status_code, unknown.json()) == (known.status_code, known.json()) == (202, {"status": "accepted"})

    token = await box.token_for(user.email, "/reset-password")
    weak = await client.post(f"{API}/auth/password/reset", json={"token": token, "password": "short"})
    assert weak.json()["error"]["code"] == "weak_password"
    new_password = "a brand new passphrase"
    response = await client.post(f"{API}/auth/password/reset", json={"token": token, "password": new_password})
    assert response.status_code == 200
    again = await client.post(f"{API}/auth/password/reset", json={"token": token, "password": new_password})
    assert again.json()["error"]["code"] == "invalid_token"

    assert (await signed_in_client.get(f"{API}/me")).status_code == 401  # every session signed out
    assert (await login(client, user.email)).status_code == 401
    assert (await login(client, user.email, new_password)).status_code == 200


async def test_expired_reset_token_is_rejected(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = mailbox(monkeypatch)
    user = await create_user(admin_db)
    client = await browser(make_client)
    await client.post(f"{API}/auth/password/forgot", json={"email": user.email})
    token = await box.token_for(user.email, "/reset-password")
    frozen = freeze_clock(monkeypatch)
    frozen.advance(hours=1, seconds=1)
    response = await client.post(f"{API}/auth/password/reset", json={"token": token, "password": "another passphrase"})
    assert response.json()["error"]["code"] == "invalid_token"


async def test_logout_deletes_the_session(make_client: ClientFactory, admin_db: Database) -> None:
    client, user = await signed_in(make_client, admin_db)
    response = await client.post(f"{API}/auth/logout")
    assert response.status_code == 200
    assert "max-age=0" in _flags(response, "__Host-dx_session")
    assert (await client.get(f"{API}/me")).status_code == 401
    async with admin_db.sessionmaker() as session:
        remaining = (await session.execute(select(func.count()).where(UserSession.user_id == user.id))).scalar_one()
        actions = set(
            (
                await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.actor_user_id == user.id))
            ).scalars()
        )
    assert remaining == 0
    assert {"user.login", "user.logout"} <= actions


async def test_idle_and_absolute_session_expiry(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    client, _ = await signed_in(make_client, admin_db)

    frozen.advance(hours=11, minutes=59)
    assert (await client.get(f"{API}/me")).status_code == 200  # activity resets the idle timer
    frozen.advance(hours=11, minutes=59)
    assert (await client.get(f"{API}/me")).status_code == 200
    frozen.advance(hours=12)
    assert (await client.get(f"{API}/me")).status_code == 401  # idle for 12 h

    client, _ = await signed_in(make_client, admin_db)
    started = frozen.now
    while frozen.now - started < timedelta(days=30) - timedelta(hours=11):  # active every 11 h, but ...
        frozen.advance(hours=11)
        assert (await client.get(f"{API}/me")).status_code == 200
    frozen.advance(hours=11)
    assert (await client.get(f"{API}/me")).status_code == 401  # ... 30 days is the absolute limit


async def test_last_seen_written_at_most_once_a_minute(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = freeze_clock(monkeypatch)
    client, user = await signed_in(make_client, admin_db)

    async def last_seen() -> object:
        async with admin_db.sessionmaker() as session:
            return (
                await session.execute(select(UserSession.last_seen_at).where(UserSession.user_id == user.id))
            ).scalar_one()

    start = await last_seen()
    frozen.advance(seconds=30)
    await client.get(f"{API}/me")
    assert await last_seen() == start
    frozen.advance(seconds=31)
    await client.get(f"{API}/me")
    assert await last_seen() == frozen.now


async def test_session_state_for_signed_in_user_rotates_csrf_with_the_session(
    make_client: ClientFactory, admin_db: Database
) -> None:
    client, user = await signed_in(make_client, admin_db)
    state = (await client.get(f"{API}/auth/session")).json()
    assert state["user"]["email"] == user.email
    assert state["csrf_token"] == client.cookies.get("__Host-dx_csrf")
    other, _ = await signed_in(make_client, admin_db, email=None)
    assert (await other.get(f"{API}/auth/session")).json()["csrf_token"] != state["csrf_token"]


async def test_change_password_signs_out_other_sessions_only(make_client: ClientFactory, admin_db: Database) -> None:
    first, user = await signed_in(make_client, admin_db)
    second = await browser(make_client)
    assert (await login(second, user.email)).status_code == 200

    wrong = await first.post(
        f"{API}/me/password", json={"current_password": "nope nope nope", "new_password": "new passphrase 1"}
    )
    assert wrong.status_code == 401
    response = await first.post(
        f"{API}/me/password", json={"current_password": PASSWORD, "new_password": "new passphrase 1"}
    )
    assert response.status_code == 200
    assert (await first.get(f"{API}/me")).status_code == 200
    assert (await second.get(f"{API}/me")).status_code == 401


async def test_list_and_revoke_sessions(make_client: ClientFactory, admin_db: Database) -> None:
    first, user = await signed_in(make_client, admin_db)
    second = await browser(make_client)
    await login(second, user.email)
    sessions = (await first.get(f"{API}/me/sessions")).json()
    assert len(sessions) == 2
    assert sum(s["current"] for s in sessions) == 1
    other = next(s for s in sessions if not s["current"])
    assert other["id"].startswith("ses_")
    assert other["ip"].startswith("10.")
    assert (await first.delete(f"{API}/me/sessions/{other['id']}")).status_code == 200
    assert (await second.get(f"{API}/me")).status_code == 401
    assert (await first.delete(f"{API}/me/sessions/{other['id']}")).status_code == 404
    assert (await first.delete(f"{API}/me/sessions/garbage")).status_code == 404


async def test_update_profile(make_client: ClientFactory, admin_db: Database) -> None:
    client, _ = await signed_in(make_client, admin_db)
    response = await client.patch(f"{API}/me", json={"name": "  Grace Hopper "})
    assert response.json()["name"] == "Grace Hopper"
    assert (await client.get(f"{API}/auth/session")).json()["user"]["name"] == "Grace Hopper"


async def test_resend_verification(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = mailbox(monkeypatch)
    user = await create_user(admin_db, verified=False)
    client = await browser(make_client)
    response = await client.post(f"{API}/auth/verify-email/resend", json={"email": user.email})
    assert response.status_code == 202
    token = await box.token_for(user.email, "/verify-email")
    assert (await client.post(f"{API}/auth/verify-email", json={"token": token})).status_code == 200
    assert (await login(client, user.email)).status_code == 200


@pytest.mark.parametrize("email", ["someone@mailinator.com", "someone@inbox.Mailinator.com", "x@0-mail.com"])
async def test_disposable_addresses_cant_sign_up_when_billing_is_on(make_client: ClientFactory, email: str) -> None:
    """The free tier's abuse guard (§14.2, deferred from M8): a vendored CC0 list, subdomains included."""
    client = await browser(make_client, create_app(make_settings(billing_provider="fake")))
    response = await client.post(f"{API}/auth/register", json={"name": "N", "email": email, "password": PASSWORD})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "disposable_email"
    assert response.json()["error"]["field"] == "email"


async def test_disposable_addresses_are_fine_without_billing_and_real_ones_with_it(make_client: ClientFactory) -> None:
    assert is_disposable("a@mailinator.com")
    assert not is_disposable("a@gmail.com")
    assert not is_disposable("a@example.com")
    self_hosted = await browser(make_client)
    response = await self_hosted.post(
        f"{API}/auth/register", json={"name": "N", "email": f"{uuid.uuid4().hex}@mailinator.com", "password": PASSWORD}
    )
    assert response.status_code == 202
    cloud = await browser(make_client, create_app(make_settings(billing_provider="fake")))
    response = await cloud.post(
        f"{API}/auth/register", json={"name": "N", "email": unique_email(), "password": PASSWORD}
    )
    assert response.status_code == 202

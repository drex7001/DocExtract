"""OIDC login against an in-process mock provider (M2 acceptance): happy path, account linking rules,
and every way an ID token or the browser round trip can be wrong."""

from __future__ import annotations

import time
import uuid
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from joserfc.jwk import RSAKey
from pydantic import SecretStr
from sqlalchemy import select

from docextract.app import create_app
from docextract.audit.models import AuditLogEntry
from docextract.auth.models import User, UserIdentity
from docextract.auth.oidc import OIDCClient
from docextract.auth.oidc_routes import safe_next
from docextract.db.engine import Database

from .authutil import API, PASSWORD, ClientFactory, browser, create_user, login, mailbox
from .conftest import make_settings
from .oidc_mock import MockIdP


def _oidc_app(idp: MockIdP, provider: str = "generic") -> object:
    if provider == "generic":
        settings = make_settings(
            oidc_generic_issuer=idp.issuer,
            oidc_generic_client_id=idp.client_id,
            oidc_generic_client_secret=SecretStr(idp.client_secret),
            oidc_generic_name="Acme SSO",
        )
    else:
        settings = make_settings(
            oidc_microsoft_client_id=idp.client_id, oidc_microsoft_client_secret=SecretStr(idp.client_secret)
        )
    app = create_app(settings)
    app.state.oidc = OIDCClient(transport=idp.transport())
    return app


async def _round_trip(
    client: httpx.AsyncClient, idp: MockIdP, *, provider: str = "generic", next_path: str = "/o/acme", **claims: object
) -> httpx.Response:
    start = await client.get(f"{API}/auth/oidc/{provider}/start", params={"next": next_path})
    assert start.status_code == 302, start.text
    location = start.headers["location"]
    assert location.startswith(f"{idp.base}/authorize?")
    code = idp.authorize(location, **claims)  # type: ignore[arg-type]
    state = parse_qs(urlparse(location).query)["state"][0]
    return await client.get(f"{API}/auth/oidc/{provider}/callback", params={"code": code, "state": state})


def _location(response: httpx.Response) -> str:
    assert response.status_code == 302, response.text
    return response.headers["location"]


async def _identities(admin_db: Database, subject: str) -> list[UserIdentity]:
    async with admin_db.sessionmaker() as session:
        return list((await session.execute(select(UserIdentity).where(UserIdentity.subject == subject))).scalars())


@pytest.fixture
def idp() -> MockIdP:
    return MockIdP()


async def test_meta_lists_configured_providers(make_client: ClientFactory, idp: MockIdP) -> None:
    client = await make_client(app=_oidc_app(idp))
    providers = (await client.get(f"{API}/meta")).json()["oidc_providers"]
    assert providers == [{"id": "generic", "name": "Acme SSO"}]
    plain = await make_client()
    assert (await plain.get(f"{API}/meta")).json()["oidc_providers"] == []


async def test_new_user_signs_in_and_returns(make_client: ClientFactory, admin_db: Database, idp: MockIdP) -> None:
    app = _oidc_app(idp)
    client = await browser(make_client, app=app)
    subject = f"sub-{uuid.uuid4().hex}"
    response = await _round_trip(client, idp, sub=subject, name="Grace")
    assert _location(response) == "/o/acme"
    assert "__Host-dx_oidc=" in response.headers.get("set-cookie", "")  # state cookie cleared
    me = (await client.get(f"{API}/me")).json()
    assert (me["email"], me["name"], me["email_verified"], me["has_password"]) == (
        f"{subject}@example.com",
        "Grace",
        True,
        False,
    )
    [token_request] = idp.token_requests[-1:]
    assert token_request["grant_type"] == "authorization_code"
    assert "client_secret" not in token_request  # client_secret_basic

    # Later logins find the user by (provider, subject), even if the email at the provider changed.
    again = await browser(make_client, app=app)
    await _round_trip(again, idp, sub=subject, email="changed@example.com")
    assert (await again.get(f"{API}/me")).json()["email"] == f"{subject}@example.com"
    identities = await _identities(admin_db, subject)
    assert len(identities) == 1
    assert identities[0].email == "changed@example.com"


async def test_verified_email_links_an_existing_account(
    make_client: ClientFactory, admin_db: Database, idp: MockIdP
) -> None:
    user = await create_user(admin_db, verified=False)
    client = await browser(make_client, app=_oidc_app(idp))
    await _round_trip(client, idp, sub=f"sub-{uuid.uuid4().hex}", email=user.email)
    me = (await client.get(f"{API}/me")).json()
    assert me["id"].startswith("usr_")
    assert me["email"] == user.email
    assert me["has_password"] is True
    assert me["email_verified"] is True  # the provider verified it
    async with admin_db.sessionmaker() as session:
        actions = set(
            (
                await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.actor_user_id == user.id))
            ).scalars()
        )
    assert {"user.oidc_linked", "user.login"} <= actions


async def test_unverified_email_never_takes_over_an_existing_account(
    make_client: ClientFactory, admin_db: Database, idp: MockIdP
) -> None:
    user = await create_user(admin_db)
    client = await browser(make_client, app=_oidc_app(idp))
    subject = f"sub-{uuid.uuid4().hex}"
    response = await _round_trip(client, idp, sub=subject, email=user.email, email_verified=False)
    assert _location(response) == "/login#error=oidc_account_exists"
    assert (await client.get(f"{API}/me")).status_code == 401
    assert await _identities(admin_db, subject) == []


async def test_unverified_new_account_must_verify_by_email(
    make_client: ClientFactory, admin_db: Database, idp: MockIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    box = mailbox(monkeypatch)
    client = await browser(make_client, app=_oidc_app(idp))
    subject = f"sub-{uuid.uuid4().hex}"
    response = await _round_trip(client, idp, sub=subject, email_verified=None)
    assert _location(response) == "/login#notice=verify_email"
    assert (await client.get(f"{API}/me")).status_code == 401
    token = await box.token_for(f"{subject}@example.com", "/verify-email")
    assert (await client.post(f"{API}/auth/verify-email", json={"token": token})).status_code == 200
    await _round_trip(client, idp, sub=subject)
    assert (await client.get(f"{API}/me")).status_code == 200


@pytest.mark.parametrize(
    ("claims", "error"),
    [
        ({"nonce": "not-the-nonce"}, "oidc_failed"),
        ({"aud": "someone-else"}, "oidc_failed"),
        ({"aud": "someone-else", "azp": "client-1"}, "oidc_failed"),  # only our own aud rule catches this
        ({"aud": ["client-1", "someone-else"], "azp": "someone-else"}, "oidc_failed"),
        ({"iss": "https://evil.test"}, "oidc_failed"),
        ({"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200}, "oidc_failed"),
        ({"nonce": None}, "oidc_failed"),
        ({"email": None}, "oidc_email_missing"),
    ],
)
async def test_bad_id_tokens_are_refused(
    make_client: ClientFactory, idp: MockIdP, claims: dict[str, object], error: str
) -> None:
    client = await browser(make_client, app=_oidc_app(idp))
    response = await _round_trip(client, idp, sub=f"sub-{uuid.uuid4().hex}", **claims)
    assert _location(response) == f"/login#error={error}"
    assert (await client.get(f"{API}/me")).status_code == 401


async def test_token_signed_by_an_unknown_key_is_refused(make_client: ClientFactory, idp: MockIdP) -> None:
    client = await browser(make_client, app=_oidc_app(idp))
    start = await client.get(f"{API}/auth/oidc/generic/start")
    code = idp.authorize(start.headers["location"], sub="x")
    grant = idp.grants[code]
    forged = idp.sign(grant.claims, key=RSAKey.generate_key(2048, parameters={"kid": "k1"}))
    idp.sign = lambda claims, key=None: forged  # type: ignore[method-assign]
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    response = await client.get(f"{API}/auth/oidc/generic/callback", params={"code": code, "state": state})
    assert _location(response) == "/login#error=oidc_failed"


async def test_rotated_provider_keys_are_refetched(make_client: ClientFactory, idp: MockIdP) -> None:
    app = _oidc_app(idp)
    first = await browser(make_client, app=app)
    await _round_trip(first, idp, sub="rotating-user")  # caches the JWKS
    idp.rotate_key()
    second = await browser(make_client, app=app)
    response = await _round_trip(second, idp, sub="rotating-user")
    assert _location(response) == "/o/acme"


async def test_state_must_match_the_cookie(make_client: ClientFactory, idp: MockIdP) -> None:
    app = _oidc_app(idp)
    client = await browser(make_client, app=app)
    start = await client.get(f"{API}/auth/oidc/generic/start")
    code = idp.authorize(start.headers["location"])
    wrong_state = await client.get(f"{API}/auth/oidc/generic/callback", params={"code": code, "state": "forged"})
    assert _location(wrong_state) == "/login#error=oidc_state"

    other_browser = await browser(make_client, app=app)  # no state cookie: a login-CSRF attempt
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    stolen = await other_browser.get(f"{API}/auth/oidc/generic/callback", params={"code": code, "state": state})
    assert _location(stolen) == "/login#error=oidc_state"


async def test_provider_errors_and_unknown_providers(make_client: ClientFactory, idp: MockIdP) -> None:
    client = await browser(make_client, app=_oidc_app(idp))
    start = await client.get(f"{API}/auth/oidc/generic/start")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    cancelled = await client.get(f"{API}/auth/oidc/generic/callback", params={"error": "access_denied", "state": state})
    assert _location(cancelled) == "/login#error=oidc_cancelled"
    assert (await client.get(f"{API}/auth/oidc/google/start")).status_code == 404

    broken = MockIdP(issuer="https://idp.test", discovery_issuer="https://other.test")
    client = await browser(make_client, app=_oidc_app(broken))
    assert _location(await client.get(f"{API}/auth/oidc/generic/start")) == "/login#error=oidc_provider_error"


async def test_second_factor_still_required(
    make_client: ClientFactory, admin_db: Database, idp: MockIdP, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pyotp

    user = await create_user(admin_db)
    client = await browser(make_client, app=_oidc_app(idp))
    await login(client, user.email)
    secret = (await client.post(f"{API}/me/totp/setup", json={"password": PASSWORD})).json()["secret"]
    await client.post(f"{API}/me/totp/enable", json={"code": pyotp.TOTP(secret).now()})
    await client.post(f"{API}/auth/logout")

    response = await _round_trip(client, idp, sub=f"sub-{uuid.uuid4().hex}", email=user.email)
    assert _location(response) == "/login#step=totp"
    assert (await client.get(f"{API}/me")).status_code == 401
    assert client.cookies.get("__Host-dx_mfa")


async def test_microsoft_multi_tenant_and_xms_edov(make_client: ClientFactory, admin_db: Database) -> None:
    tenant = "11111111-2222-3333-4444-555555555555"
    idp = MockIdP(
        issuer=f"https://login.microsoftonline.com/{tenant}/v2.0",
        discovery_issuer="https://login.microsoftonline.com/{tenantid}/v2.0",
        discovery_path="https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration",
    )
    app = _oidc_app(idp, provider="microsoft")
    client = await browser(make_client, app=app)
    verified = await _round_trip(
        client, idp, provider="microsoft", sub=f"ms-{uuid.uuid4().hex}", tid=tenant, email_verified=None, xms_edov=True
    )
    assert _location(verified) == "/o/acme"

    # Without xms_edov, Microsoft's email claim is not trusted (email_verified is ignored for Microsoft).
    other = await browser(make_client, app=app)
    unverified = await _round_trip(other, idp, provider="microsoft", sub=f"ms-{uuid.uuid4().hex}", tid=tenant)
    assert _location(unverified) == "/login#notice=verify_email"

    wrong_tenant = await browser(make_client, app=app)
    response = await _round_trip(
        wrong_tenant, idp, provider="microsoft", sub="ms-x", tid="99999999-0000-0000-0000-000000000000", xms_edov=True
    )
    assert _location(response) == "/login#error=oidc_failed"  # iss must match the tid


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/o/acme/documents?x=1", "/o/acme/documents?x=1"),
        ("//evil.example", "/"),
        ("https://evil.example", "/"),
        ("/\\evil.example", "/"),
        (None, "/"),
    ],
)
def test_next_is_same_site_only(value: str | None, expected: str) -> None:
    assert safe_next(value) == expected


async def test_users_created_by_oidc_have_no_password(
    admin_db: Database, make_client: ClientFactory, idp: MockIdP
) -> None:
    client = await browser(make_client, app=_oidc_app(idp))
    subject = f"sub-{uuid.uuid4().hex}"
    await _round_trip(client, idp, sub=subject)
    async with admin_db.sessionmaker() as session:
        user = (await session.execute(select(User).where(User.email == f"{subject}@example.com"))).scalar_one()
    assert user.password_hash is None
    change = await client.post(f"{API}/me/password", json={"current_password": "x", "new_password": PASSWORD})
    assert change.json()["error"]["code"] == "no_password"

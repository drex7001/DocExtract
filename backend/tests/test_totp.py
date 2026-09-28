"""TOTP two-factor authentication: enrolment, login challenge, replay protection, recovery codes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pyotp
import pytest
from sqlalchemy import select

from docextract.auth import totp
from docextract.auth.models import User
from docextract.db.engine import Database
from docextract.security.envelope import Keyring

from .authutil import API, PASSWORD, ClientFactory, FrozenClock, browser, freeze_clock, login, signed_in
from .conftest import make_settings

START = datetime(2026, 9, 28, 12, 0, 0, tzinfo=UTC)


def _code(secret: str, at: datetime) -> str:
    return pyotp.TOTP(secret).at(at)


async def _enrol(client: httpx.AsyncClient, frozen: FrozenClock) -> tuple[str, list[str]]:
    setup = await client.post(f"{API}/me/totp/setup", json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/DocExtract:")
    enable = await client.post(f"{API}/me/totp/enable", json={"code": _code(secret, frozen.now)})
    assert enable.status_code == 200, enable.text
    return secret, enable.json()["recovery_codes"]


@pytest.fixture
def frozen(monkeypatch: pytest.MonkeyPatch) -> FrozenClock:
    return freeze_clock(monkeypatch, START)


async def test_enrolment_stores_the_secret_encrypted(
    make_client: ClientFactory, admin_db: Database, frozen: FrozenClock
) -> None:
    client, user = await signed_in(make_client, admin_db)
    wrong_password = await client.post(f"{API}/me/totp/setup", json={"password": "not my password"})
    assert wrong_password.status_code == 401

    secret, codes = await _enrol(client, frozen)
    assert len(codes) == 10
    assert len(set(codes)) == 10
    async with admin_db.sessionmaker() as session:
        row = (await session.execute(select(User).where(User.id == user.id))).scalar_one()
    assert row.totp_enabled_at is not None
    assert row.totp_secret_enc is not None
    assert secret.encode() not in row.totp_secret_enc
    keyring = Keyring.from_settings(make_settings())
    assert keyring.decrypt(row.totp_secret_enc, context=totp.totp_context(user.id)).decode() == secret
    assert all(code not in row.recovery_code_hashes for code in codes)  # stored hashed
    assert (await client.get(f"{API}/me")).json()["totp_enabled"] is True
    again = await client.post(f"{API}/me/totp/setup", json={"password": PASSWORD})
    assert again.json()["error"]["code"] == "totp_already_enabled"


async def test_enable_requires_a_valid_code(
    make_client: ClientFactory, admin_db: Database, frozen: FrozenClock
) -> None:
    client, _ = await signed_in(make_client, admin_db)
    not_started = await client.post(f"{API}/me/totp/enable", json={"code": "123456"})
    assert not_started.json()["error"]["code"] == "totp_not_set_up"
    await client.post(f"{API}/me/totp/setup", json={"password": PASSWORD})
    wrong = await client.post(f"{API}/me/totp/enable", json={"code": "000000"})
    assert wrong.json()["error"]["code"] == "invalid_totp"
    assert (await client.get(f"{API}/me")).json()["totp_enabled"] is False


async def test_login_requires_the_second_factor_and_refuses_replays(
    make_client: ClientFactory, admin_db: Database, frozen: FrozenClock
) -> None:
    client, user = await signed_in(make_client, admin_db)
    secret, _ = await _enrol(client, frozen)
    await client.post(f"{API}/auth/logout")
    frozen.advance(seconds=60)

    step1 = await login(client, user.email)
    assert step1.json() == {"status": "totp_required", "user": None}
    assert (await client.get(f"{API}/me")).status_code == 401  # no session yet
    assert client.cookies.get("__Host-dx_mfa")

    wrong = await client.post(f"{API}/auth/login/totp", json={"code": "000000"})
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_totp"

    code = _code(secret, frozen.now)
    ok = await client.post(f"{API}/auth/login/totp", json={"code": code})
    assert ok.status_code == 200, ok.text
    assert ok.json()["user"]["totp_enabled"] is True
    assert (await client.get(f"{API}/me")).status_code == 200

    # The same code, observed and replayed from another browser within its validity window, fails.
    attacker = await browser(make_client)
    assert (await login(attacker, user.email)).json()["status"] == "totp_required"
    replay = await attacker.post(f"{API}/auth/login/totp", json={"code": code})
    assert replay.json()["error"]["code"] == "invalid_totp"


async def test_totp_accepts_one_step_of_clock_drift(
    make_client: ClientFactory, admin_db: Database, frozen: FrozenClock
) -> None:
    client, user = await signed_in(make_client, admin_db)
    secret, _ = await _enrol(client, frozen)
    frozen.advance(minutes=5)
    other = await browser(make_client)
    await login(other, user.email)
    behind = _code(secret, frozen.now - timedelta(seconds=30))
    assert (await other.post(f"{API}/auth/login/totp", json={"code": behind})).status_code == 200


async def test_recovery_codes_work_once(make_client: ClientFactory, admin_db: Database, frozen: FrozenClock) -> None:
    client, user = await signed_in(make_client, admin_db)
    _, codes = await _enrol(client, frozen)
    for attempt, expected in ((codes[0], 200), (codes[0], 401), (codes[1].upper().replace("-", " "), 200)):
        other = await browser(make_client)
        await login(other, user.email)
        response = await other.post(f"{API}/auth/login/totp", json={"recovery_code": attempt})
        assert response.status_code == expected, (attempt, response.text)


async def test_second_step_expires_and_is_throttled(
    make_client: ClientFactory, admin_db: Database, frozen: FrozenClock
) -> None:
    client, user = await signed_in(make_client, admin_db)
    secret, _ = await _enrol(client, frozen)
    other = await browser(make_client)
    await login(other, user.email)
    frozen.advance(minutes=5, seconds=1)
    expired = await other.post(f"{API}/auth/login/totp", json={"code": _code(secret, frozen.now)})
    assert expired.json()["error"]["code"] == "login_expired"

    await login(other, user.email)
    for _ in range(5):
        assert (await other.post(f"{API}/auth/login/totp", json={"code": "000000"})).status_code == 401
    throttled = await other.post(f"{API}/auth/login/totp", json={"code": _code(secret, frozen.now)})
    assert throttled.status_code == 429


async def test_without_a_ticket_the_second_step_fails(make_client: ClientFactory) -> None:
    client = await browser(make_client)
    response = await client.post(f"{API}/auth/login/totp", json={"code": "123456"})
    assert response.json()["error"]["code"] == "login_expired"


async def test_disable_and_regenerate(make_client: ClientFactory, admin_db: Database, frozen: FrozenClock) -> None:
    client, user = await signed_in(make_client, admin_db)
    secret, old_codes = await _enrol(client, frozen)

    frozen.advance(seconds=30)
    regenerated = await client.post(f"{API}/me/totp/recovery-codes", json={"code": _code(secret, frozen.now)})
    new_codes = regenerated.json()["recovery_codes"]
    assert set(new_codes).isdisjoint(old_codes)

    frozen.advance(seconds=30)
    no_password = await client.post(f"{API}/me/totp/disable", json={"code": _code(secret, frozen.now)})
    assert no_password.status_code == 401
    disabled = await client.post(f"{API}/me/totp/disable", json={"recovery_code": new_codes[0], "password": PASSWORD})
    assert disabled.status_code == 200, disabled.text
    assert (await client.get(f"{API}/me")).json()["totp_enabled"] is False
    other = await browser(make_client)
    assert (await login(other, user.email)).json()["status"] == "ok"


def test_matching_step_rejects_malformed_codes() -> None:
    secret = totp.new_secret()
    assert totp.matching_step(secret, "12345", now=START, last_step=None) is None
    assert totp.matching_step(secret, "abcdef", now=START, last_step=None) is None
    code = _code(secret, START)
    assert totp.matching_step(secret, f"{code[:3]} {code[3:]}", now=START, last_step=None) is not None

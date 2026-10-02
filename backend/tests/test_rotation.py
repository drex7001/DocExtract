"""Master-key rotation end to end (D-024): values under the old key stay readable with
ENCRYPTION_PREVIOUS_KEYS, `rotate-keys` re-wraps them, the doctor reports leftovers and unknown keys."""

from __future__ import annotations

import uuid

import pytest
from pydantic import SecretStr
from sqlalchemy import delete, select, update

from docextract import doctor
from docextract.auth import totp
from docextract.auth.models import User
from docextract.db.engine import Database
from docextract.llm.models import LlmCredential
from docextract.plugins import PluginRegistry
from docextract.security.envelope import Keyring, kid_of
from docextract.security.rotation import key_status, rewrap_all
from docextract.storage.byo import options_context
from docextract.storage.models import StorageConfig
from docextract.webhooks.models import WebhookEndpoint

from .authutil import create_user
from .conftest import make_settings

OLD = "old-master-key-" + "a" * 40
NEW = "new-master-key-" + "b" * 40


@pytest.fixture(autouse=True)
async def _forget_foreign_keys(admin_db: Database) -> object:
    """Values encrypted here use throwaway master keys; drop them so later doctor runs stay green."""
    yield
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            update(User)
            .where(User.totp_enabled_at.is_(None), User.totp_secret_enc.is_not(None))
            .values(totp_secret_enc=None)
        )


async def _encrypt_for(admin_db: Database, user: User, keyring: Keyring, secret: bytes) -> None:
    blob = keyring.encrypt(secret, context=totp.totp_context(user.id))
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(update(User).where(User.id == user.id).values(totp_secret_enc=blob))


async def _blob(admin_db: Database, user_id: uuid.UUID) -> bytes:
    async with admin_db.sessionmaker() as session:
        value = (await session.execute(select(User.totp_secret_enc).where(User.id == user_id))).scalar_one()
    assert value is not None
    return bytes(value)


async def test_rotation_rewraps_values_under_previous_keys(admin_db: Database) -> None:
    old_ring = Keyring(OLD)
    rotated_ring = Keyring(NEW, [OLD])
    users = [await create_user(admin_db) for _ in range(3)]
    for index, user in enumerate(users):
        await _encrypt_for(admin_db, user, old_ring, f"secret-{index}".encode())

    before = await key_status(admin_db.engine, rotated_ring)
    assert before.previous >= 3
    dry = await rewrap_all(admin_db.engine, rotated_ring, dry_run=True)
    assert dry.previous == before.previous
    assert kid_of(await _blob(admin_db, users[0].id)) == old_ring.current_kid  # dry run changed nothing

    after = await rewrap_all(admin_db.engine, rotated_ring)
    assert after.previous == 0
    only_new = Keyring(NEW)
    for index, user in enumerate(users):
        blob = await _blob(admin_db, user.id)
        assert kid_of(blob) == only_new.current_kid
        assert only_new.decrypt(blob, context=totp.totp_context(user.id)) == f"secret-{index}".encode()


async def test_doctor_reports_previous_and_unknown_keys(admin_db: Database, migrated_database: str) -> None:
    user = await create_user(admin_db)
    await _encrypt_for(admin_db, user, Keyring("mystery-key-" + "c" * 40), b"secret")
    settings = make_settings(encryption_master_key=SecretStr(NEW))
    results = {r.name: r for r in await doctor.run_doctor(settings, PluginRegistry(settings=settings))}
    assert results["encryption"].status is doctor.Status.FAIL
    assert "DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS" in (results["encryption"].hint or "")

    async with admin_db.sessionmaker() as session, session.begin():  # leave only previous-key values
        await session.execute(update(User).where(User.totp_secret_enc.is_not(None)).values(totp_secret_enc=None))
        await session.execute(delete(WebhookEndpoint))  # other tests' endpoints use the test key
        await session.execute(delete(LlmCredential))
        # Other tests' buckets are referenced by documents: wrap their options with the old key instead.
        for config in (await session.execute(select(StorageConfig))).scalars():
            config.options_enc = Keyring(OLD).encrypt(b"{}", context=options_context(config.id))
    await _encrypt_for(admin_db, user, Keyring(OLD), b"secret")
    settings = make_settings(encryption_master_key=SecretStr(NEW), encryption_previous_keys=SecretStr(OLD))
    results = {r.name: r for r in await doctor.run_doctor(settings, PluginRegistry(settings=settings))}
    assert results["encryption"].status is doctor.Status.WARN
    assert "rotate-keys" in (results["encryption"].hint or "")


async def test_email_check(monkeypatch: pytest.MonkeyPatch) -> None:
    console = make_settings()
    ctx = doctor.DoctorContext(console, PluginRegistry(settings=console))
    assert (await doctor.check_email(ctx)).status is doctor.Status.WARN

    smtp = make_settings(email_backend="smtp", smtp_host="127.0.0.1", smtp_port=1)  # nothing listens there
    ctx = doctor.DoctorContext(smtp, PluginRegistry(settings=smtp))
    result = await doctor.check_email(ctx)
    assert result.status is doctor.Status.FAIL
    assert "127.0.0.1:1" in result.message

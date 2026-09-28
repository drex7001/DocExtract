"""Account and invitation emails: tokens are minted inside the task and stored hashed; links carry
the token in the URL fragment; SMTP and console backends."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, text

from docextract import clock
from docextract.auth import emails
from docextract.auth.models import User, UserToken
from docextract.db.engine import Database
from docextract.db.rls import scoped_session
from docextract.email import messages
from docextract.email.backends import ConsoleBackend, EmailMessage, MemoryBackend, SMTPBackend, backend_for
from docextract.ids import uuid7
from docextract.orgs.models import Invitation, Membership, Organization
from docextract.queue.jobqueue import ProcrastinateJobQueue, job_for
from docextract.queue.resources import resources, worker_resources
from docextract.queue.runner import run_worker
from docextract.queue.tasks import send_verification_email
from docextract.security.tokens import token_hash

from .conftest import make_settings, unique_slug

FRAGMENT_TOKEN = re.compile(r"#token=([A-Za-z0-9_-]+)")


async def _user(admin_db: Database, *, verified: bool = False) -> User:
    user = User(id=uuid7(), email=f"{uuid.uuid4().hex}@example.com", name="Ada")
    if verified:
        user.email_verified_at = clock.utcnow()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(user)
    return user


def _token_from(message: EmailMessage, path: str) -> str:
    assert f"http://localhost:8000{path}#token=" in message.text
    match = FRAGMENT_TOKEN.search(message.text)
    assert match is not None
    return match.group(1)


async def test_verification_email_mints_a_hashed_token(app_db: Database, admin_db: Database) -> None:
    user = await _user(admin_db)
    outbox = MemoryBackend()
    async with worker_resources(make_settings(), email=outbox, db=app_db) as res:
        assert await emails.send_verification(res, user.id)
    [message] = outbox.outbox
    assert message.to == user.email
    token = _token_from(message, "/verify-email")
    assert token not in message.html.split("href=")[0]  # only inside the link
    async with scoped_session(app_db, user_id=user.id) as session:
        stored = (await session.execute(select(UserToken).where(UserToken.user_id == user.id))).scalar_one()
    assert stored.purpose == "verify_email"
    assert stored.token_hash == token_hash(token)
    assert timedelta(hours=47) < stored.expires_at - clock.utcnow() <= timedelta(hours=48)


async def test_verification_skipped_for_verified_or_missing_users(app_db: Database, admin_db: Database) -> None:
    user = await _user(admin_db, verified=True)
    outbox = MemoryBackend()
    async with worker_resources(make_settings(), email=outbox, db=app_db) as res:
        assert not await emails.send_verification(res, user.id)
        assert not await emails.send_verification(res, uuid7())
    assert outbox.outbox == []


async def test_password_reset_and_account_exists(app_db: Database, admin_db: Database) -> None:
    user = await _user(admin_db, verified=True)
    outbox = MemoryBackend()
    async with worker_resources(make_settings(), email=outbox, db=app_db) as res:
        assert await emails.send_password_reset(res, user.id)
        assert await emails.send_account_exists(res, user.id)
    reset, exists = outbox.outbox
    _token_from(reset, "/reset-password")
    assert "1 hour" in reset.text
    assert "already exists" in exists.text
    assert "#token=" not in exists.text


async def test_invitation_email_rotates_the_token(app_db: Database, admin_db: Database) -> None:
    inviter = await _user(admin_db, verified=True)
    org_id, invitation_id = uuid7(), uuid7()
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(Organization(id=org_id, name="Acme <Ltd>", slug=unique_slug()))
        await session.flush()
        session.add(Membership(organization_id=org_id, user_id=inviter.id, role="owner"))
        session.add(
            Invitation(
                id=invitation_id,
                organization_id=org_id,
                email="new@example.com",
                role="developer",
                invited_by=inviter.id,
                expires_at=clock.utcnow() + timedelta(days=7),
            )
        )
    outbox = MemoryBackend()
    async with worker_resources(make_settings(), email=outbox, db=app_db) as res:
        assert await emails.send_invitation(res, org_id, invitation_id)
        assert await emails.send_invitation(res, org_id, invitation_id)  # resend
    first, second = outbox.outbox
    assert first.subject == "Join Acme <Ltd> on DocExtract"
    assert "Ada invited you" in first.text
    assert "Acme &lt;Ltd&gt;" in first.html  # escaped in HTML
    first_token, second_token = _token_from(first, "/invitations/accept"), _token_from(second, "/invitations/accept")
    async with admin_db.sessionmaker() as session:
        stored = (await session.get(Invitation, invitation_id)).token_hash  # type: ignore[union-attr]
    assert stored == token_hash(second_token) != token_hash(first_token)  # the old link stops working


async def test_email_job_runs_on_a_real_worker(
    app_db: Database, admin_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await _user(admin_db)
    outbox = MemoryBackend()
    monkeypatch.setattr("docextract.queue.resources.backend_for", lambda settings: outbox)
    async with app_db.sessionmaker() as session, session.begin():
        await ProcrastinateJobQueue().defer_in_tx(session, job_for(send_verification_email, user_id=str(user.id)))
    async with admin_db.engine.connect() as connection:
        args = (
            await connection.execute(
                text("SELECT args FROM procrastinate_jobs WHERE task_name = 'email.verify_email' ORDER BY id DESC")
            )
        ).first()
    assert args is not None
    assert args[0] == {"user_id": str(user.id)}  # no token in job arguments
    await run_worker(
        make_settings(), name="test", queues=["email"], concurrency=1, wait=False, install_signal_handlers=False
    )
    assert user.email in [message.to for message in outbox.outbox]


def test_resources_outside_a_worker_fail_loudly() -> None:
    with pytest.raises(RuntimeError, match="not open"):
        resources()


def test_backend_selection_and_smtp_message() -> None:
    assert isinstance(backend_for(make_settings()), ConsoleBackend)
    settings = make_settings(
        email_backend="ses",
        smtp_host="email-smtp.eu-west-1.amazonaws.com",
        email_from="DocExtract <no-reply@docextract.example.com>",
    )
    backend = backend_for(settings)
    assert isinstance(backend, SMTPBackend)
    mime = backend._mime(messages.account_exists(settings, to="a@example.com", name="A"))
    assert mime["From"] == "DocExtract <no-reply@docextract.example.com>"
    assert mime["Message-ID"].endswith("@docextract.example.com>")
    assert mime.is_multipart()
    assert [part.get_content_type() for part in mime.iter_parts()] == ["text/plain", "text/html"]


async def test_smtp_backend_uses_starttls_and_login(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, int, bool]] = []

    class FakeSMTP:
        def __init__(self, host: str, port: int, timeout: float) -> None:
            self.tls = False
            sent.append((host, port, False))

        def starttls(self, context: object) -> None:
            self.tls = True

        def login(self, user: str, password: str) -> None:
            assert (user, password) == ("mailer", "pw")

        def send_message(self, message: object) -> None:
            sent[-1] = (sent[-1][0], sent[-1][1], self.tls)

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr("docextract.email.backends.smtplib.SMTP", FakeSMTP)
    from pydantic import SecretStr

    settings = make_settings(
        email_backend="smtp", smtp_host="mail.example.com", smtp_username="mailer", smtp_password=SecretStr("pw")
    )
    await SMTPBackend(settings).send(messages.account_exists(settings, to="a@example.com", name="A"))
    assert sent == [("mail.example.com", 587, True)]

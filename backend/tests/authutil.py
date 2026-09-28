"""Helpers for tests that act like a browser against the internal API (cookies + CSRF header), seed
accounts and organizations, move the clock, and read the emails the real worker sends."""

from __future__ import annotations

import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from docextract import clock
from docextract.auth.models import User
from docextract.auth.passwords import hash_password
from docextract.auth.sessions import CSRF_COOKIE
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.email.backends import EmailMessage, MemoryBackend
from docextract.ids import uuid7
from docextract.orgs.models import Membership, Organization
from docextract.queue.runner import run_worker

from .conftest import make_settings, unique_slug

PASSWORD = "correct horse battery staple"
API = "/api/internal"
ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]


def unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}@example.com"


async def _add_csrf_header(request: httpx.Request, client: httpx.AsyncClient) -> None:
    if "x-csrf-token" not in request.headers:
        token = client.cookies.get(CSRF_COOKIE)
        if token:
            request.headers["X-CSRF-Token"] = token


async def browser(make_client: ClientFactory, app: FastAPI | None = None) -> httpx.AsyncClient:
    """A client that behaves like the SPA: fetches the session state first, then echoes the CSRF
    cookie in `X-CSRF-Token` on every request."""
    client = await make_client(app=app)

    async def hook(request: httpx.Request) -> None:
        await _add_csrf_header(request, client)

    client.event_hooks["request"] = [hook]
    response = await client.get(f"{API}/auth/session")
    assert response.status_code == 200, response.text
    return client


async def login(client: httpx.AsyncClient, email: str, password: str = PASSWORD) -> httpx.Response:
    return await client.post(f"{API}/auth/login", json={"email": email, "password": password})


async def create_user(
    admin_db: Database,
    *,
    email: str | None = None,
    password: str | None = PASSWORD,
    verified: bool = True,
    name: str = "Test User",
    platform_admin: bool = False,
) -> User:
    user = User(
        id=uuid7(),
        email=email or unique_email(),
        name=name,
        password_hash=hash_password(password) if password else None,
        email_verified_at=clock.utcnow() if verified else None,
        is_platform_admin=platform_admin,
    )
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(user)
    return user


async def create_org(admin_db: Database, *members: tuple[User, str], name: str = "Acme") -> Organization:
    org = Organization(id=uuid7(), name=name, slug=unique_slug("acme"))
    async with admin_db.sessionmaker() as session, session.begin():
        session.add(org)
        await session.flush()
        for user, role in members:
            session.add(Membership(organization_id=org.id, user_id=user.id, role=role))
    return org


async def signed_in(
    make_client: ClientFactory, admin_db: Database, **user_kwargs: object
) -> tuple[httpx.AsyncClient, User]:
    user = await create_user(admin_db, **user_kwargs)  # type: ignore[arg-type]
    client = await browser(make_client)
    response = await login(client, user.email)
    assert response.status_code == 200, response.text
    return client, user


class FrozenClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


def freeze_clock(monkeypatch: pytest.MonkeyPatch, start: datetime | None = None) -> FrozenClock:
    frozen = FrozenClock(start or datetime.now(UTC).replace(microsecond=0))
    monkeypatch.setattr(clock, "utcnow", frozen)
    return frozen


@dataclass
class Mailbox:
    """Delivers queued email jobs with the real worker and keeps the messages."""

    settings: Settings
    backend: MemoryBackend = field(default_factory=MemoryBackend)

    async def deliver(self) -> list[EmailMessage]:
        await run_worker(
            self.settings, name="mail", queues=["email"], concurrency=1, wait=False, install_signal_handlers=False
        )
        return self.backend.outbox

    async def last_to(self, address: str) -> EmailMessage:
        messages = [m for m in await self.deliver() if m.to == address]
        assert messages, f"no email to {address}"
        return messages[-1]

    async def token_for(self, address: str, path: str) -> str:
        message = await self.last_to(address)
        match = re.search(re.escape(path) + r"#token=([A-Za-z0-9_-]+)", message.text)
        assert match, message.text
        return match.group(1)


def mailbox(monkeypatch: pytest.MonkeyPatch, settings: Settings | None = None) -> Mailbox:
    box = Mailbox(settings or make_settings())
    monkeypatch.setattr("docextract.queue.resources.backend_for", lambda _settings: box.backend)
    return box

"""Webhooks end to end (ARCHITECTURE.md §13, Appendix A.4; D-016, D-031): endpoint management through the
internal API, events from the pipeline and approval, signed deliveries to real local receivers (HTTP and
HTTPS), retries, auto-disable, test events, resend, secret rotation, per-request overrides, RLS."""

from __future__ import annotations

import functools
import ipaddress
import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select, text, update

from docextract import clock
from docextract.app import create_app
from docextract.audit.models import AuditLogEntry
from docextract.auth.models import User
from docextract.auth.permissions import Role
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.ids import decode_public_id
from docextract.orgs.models import Organization
from docextract.queue.resources import worker_resources
from docextract.security.envelope import Keyring
from docextract.security.rotation import key_status
from docextract.webhooks import delivery as webhook_delivery
from docextract.webhooks import sender, ssrf
from docextract.webhooks.models import WebhookDelivery, WebhookEndpoint
from docextract.webhooks.service import DISABLE_AFTER_FAILED_DELIVERIES, MAX_ATTEMPTS, RETRY_SCHEDULE
from docextract.webhooks.signing import verify

from . import apiutil, pipelineutil
from .authutil import API, ClientFactory, browser, create_org, create_user, freeze_clock, login
from .conftest import make_settings
from .webhookutil import Receiver, tls_for


@dataclass
class World:
    app: FastAPI
    settings: Settings
    client: httpx.AsyncClient  # signed in, the org's developer
    user: User
    org: Organization
    api_key: str

    @property
    def headers(self) -> dict[str, str]:
        return {"X-DocExtract-Org": self.org.slug}

    async def create_endpoint(self, url: str, **fields: Any) -> dict[str, Any]:
        response = await self.client.post(f"{API}/org/webhooks", json={"url": url, **fields}, headers=self.headers)
        assert response.status_code == 201, response.text
        body: dict[str, Any] = response.json()
        return body


async def make_world(
    make_client: ClientFactory, admin_db: Database, *, role: str = Role.DEVELOPER, allow_private: bool = True
) -> World:
    settings = make_settings(webhook_allow_private_networks=allow_private)
    app = create_app(settings)
    user = await create_user(admin_db)
    org = await create_org(admin_db, (user, role))
    client = await browser(make_client, app=app)
    assert (await login(client, user.email)).status_code == 200
    key, _ = await apiutil.create_api_key(admin_db, org.id)
    return World(app, settings, client, user, org, key)


@pytest.fixture
async def receiver() -> Any:
    started = await Receiver().start()
    yield started
    await started.stop()


async def deliveries(admin_db: Database, org_id: uuid.UUID) -> list[WebhookDelivery]:
    async with admin_db.sessionmaker() as session:
        rows = await session.execute(
            select(WebhookDelivery).where(WebhookDelivery.organization_id == org_id).order_by(WebhookDelivery.id)
        )
        return list(rows.scalars())


async def endpoint_row(admin_db: Database, endpoint_id: str) -> WebhookEndpoint:
    async with admin_db.sessionmaker() as session:
        row = await session.get(WebhookEndpoint, decode_public_id("whk", endpoint_id))
        assert row is not None
        return row


async def run_pending(world: World, app_db: Database, admin_db: Database, **post_options: Any) -> None:
    """Run every pending delivery of the org whose attempt is due, like the worker would."""
    post = functools.partial(sender.post, **post_options) if post_options else sender.post
    async with worker_resources(world.settings, db=app_db, llm=pipelineutil.fake_llm().runtime) as res:
        for row in await deliveries(admin_db, world.org.id):
            due = row.next_attempt_at is None or row.next_attempt_at <= clock.utcnow()
            if row.status == "pending" and due:
                await webhook_delivery.deliver(res, world.org.id, row.id, post=post)


async def upload_and_process(world: World, make_client: ClientFactory, app_db: Database, **fields: str) -> str:
    api = await make_client(app=world.app)
    response = await apiutil.upload(
        api, world.api_key, pipelineutil.seed_document("born-digital"), fields={"template": "invoice", **fields}
    )
    assert response.status_code == 202, response.text
    async with pipelineutil.pipeline_resources(world.settings, app_db, pipelineutil.fake_llm()) as res:
        await pipelineutil.run_pipeline(res, world.org.id, apiutil.extraction_uuid(response))
    public_id: str = response.json()["id"]
    return public_id


def _json(request_body: bytes) -> dict[str, Any]:
    value: dict[str, Any] = json.loads(request_body)
    return value


# ---- managing endpoints ------------------------------------------------------------------------------


async def test_endpoint_management(make_client: ClientFactory, admin_db: Database, receiver: Receiver) -> None:
    world = await make_world(make_client, admin_db)
    first = await world.create_endpoint(receiver.url(), description="ERP")
    assert first["id"].startswith("whk_")
    assert first["secret"].startswith("whsec_")
    assert first["is_default"] is True  # the organization's first endpoint
    assert first["events"] == [
        "extraction.completed",
        "extraction.needs_review",
        "extraction.failed",
        "extraction.approved",
    ]
    second = await world.create_endpoint(receiver.url("/b"), events=["extraction.failed"])
    assert second["is_default"] is False

    listed = (await world.client.get(f"{API}/org/webhooks", headers=world.headers)).json()
    assert [row["id"] for row in listed] == [first["id"], second["id"]]
    assert all("secret" not in row for row in listed)

    promoted = await world.client.patch(
        f"{API}/org/webhooks/{second['id']}", json={"is_default": True, "description": "Ops"}, headers=world.headers
    )
    assert promoted.json()["is_default"] is True
    first_now = (await world.client.get(f"{API}/org/webhooks/{first['id']}", headers=world.headers)).json()
    assert first_now["is_default"] is False  # one default per organization

    revealed = await world.client.get(f"{API}/org/webhooks/{first['id']}/secret", headers=world.headers)
    assert revealed.json()["secret"] == first["secret"]
    async with admin_db.sessionmaker() as session:
        actions = set(
            (
                await session.execute(select(AuditLogEntry.action).where(AuditLogEntry.organization_id == world.org.id))
            ).scalars()
        )
    assert {"webhook.endpoint_created", "webhook.endpoint_updated", "webhook.secret_revealed"} <= actions

    row = await endpoint_row(admin_db, first["id"])
    assert first["secret"].encode() not in row.secret_enc  # envelope-encrypted at rest

    deleted = await world.client.delete(f"{API}/org/webhooks/{second['id']}", headers=world.headers)
    assert deleted.status_code == 200
    missing = await world.client.get(f"{API}/org/webhooks/{second['id']}", headers=world.headers)
    assert missing.status_code == 404


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://hooks.example/in", "https://"),
        ("https://hooks.example/in", "resolves to 10.0.0.7"),
        ("https://169.254.169.254/latest", "metadata"),
        ("https://user:pw@hooks.example/in", "credentials"),
    ],
)
async def test_unsafe_urls_are_refused(
    make_client: ClientFactory, admin_db: Database, monkeypatch: pytest.MonkeyPatch, url: str, message: str
) -> None:
    async def resolve(host: str, port: int) -> list[ssrf.IPAddress]:
        return [ipaddress.ip_address("10.0.0.7")]

    monkeypatch.setattr(ssrf, "resolve", resolve)
    world = await make_world(make_client, admin_db, allow_private=False)
    response = await world.client.post(f"{API}/org/webhooks", json={"url": url}, headers=world.headers)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_webhook_url"
    assert message in response.json()["error"]["message"]


async def test_reviewers_cannot_manage_and_other_orgs_see_nothing(
    make_client: ClientFactory, admin_db: Database, receiver: Receiver
) -> None:
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    reviewer = await make_world(make_client, admin_db, role=Role.REVIEWER)
    response = await reviewer.client.get(f"{API}/org/webhooks", headers=reviewer.headers)
    assert response.status_code == 403
    outsider = await make_world(make_client, admin_db)
    for method, path in (
        ("GET", f"/org/webhooks/{endpoint['id']}"),
        ("GET", f"/org/webhooks/{endpoint['id']}/secret"),
        ("POST", f"/org/webhooks/{endpoint['id']}/rotate-secret"),
        ("DELETE", f"/org/webhooks/{endpoint['id']}"),
    ):
        answer = await outsider.client.request(method, f"{API}{path}", headers=outsider.headers)
        assert answer.status_code == 404, path
    no_csrf = await world.client.post(
        f"{API}/org/webhooks", json={"url": receiver.url()}, headers={**world.headers, "X-CSRF-Token": "wrong"}
    )
    assert no_csrf.status_code == 403


# ---- events and deliveries ---------------------------------------------------------------------------


async def test_pipeline_events_are_delivered_signed(
    make_client: ClientFactory, admin_db: Database, app_db: Database, receiver: Receiver
) -> None:
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    extraction_id = await upload_and_process(world, make_client, app_db)
    await run_pending(world, app_db, admin_db)

    assert len(receiver.requests) == 1
    request = receiver.requests[0]
    assert (request.method, request.path) == ("POST", "/hook")
    assert request.headers["content-type"] == "application/json"
    assert request.headers["x-docextract-event"] == "extraction.completed"
    assert request.headers["x-docextract-delivery"].startswith("whd_")
    assert request.headers["user-agent"].startswith("DocExtract-Webhooks/")
    assert verify(
        endpoint["secret"],
        timestamp=request.headers["x-docextract-timestamp"],
        signatures=request.headers["x-docextract-signature"],
        body=request.body,
        now=int(clock.utcnow().timestamp()),
    )
    payload = _json(request.body)
    assert list(payload) == ["id", "type", "created_at", "data"]  # the documented order
    assert payload["id"].startswith("evt_")
    assert payload["type"] == "extraction.completed"
    assert payload["data"] == {"extraction_id": extraction_id, "status": "completed", "metadata": {}}

    [row] = await deliveries(admin_db, world.org.id)
    assert (row.status, row.attempts, row.last_status_code, row.response_snippet) == ("succeeded", 1, 200, "ok")
    assert row.kind == "endpoint"

    log = (await world.client.get(f"{API}/org/webhooks/deliveries", headers=world.headers)).json()
    assert [entry["event"] for entry in log["data"]] == ["extraction.completed"]
    detail = (
        await world.client.get(f"{API}/org/webhooks/deliveries/{log['data'][0]['id']}", headers=world.headers)
    ).json()
    assert detail["payload"]["data"]["extraction_id"] == extraction_id
    assert detail["response_snippet"] == "ok"

    approved = await (await make_client(app=world.app)).post(
        f"/v1/extractions/{extraction_id}/approve", headers=apiutil.bearer(world.api_key)
    )
    assert approved.status_code == 200
    await run_pending(world, app_db, admin_db)
    assert _json(receiver.requests[-1].body)["type"] == "extraction.approved"


async def test_https_deliveries_are_pinned_to_the_checked_address(
    make_client: ClientFactory, admin_db: Database, app_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls = tls_for("hooks.test")
    secure = await Receiver().start(tls.server)
    try:

        async def resolve(host: str, port: int) -> list[ssrf.IPAddress]:
            assert host == "hooks.test"
            return [ipaddress.ip_address("127.0.0.1")]

        monkeypatch.setattr(ssrf, "resolve", resolve)
        world = await make_world(make_client, admin_db)
        endpoint = await world.create_endpoint(secure.url(scheme="https", host="hooks.test"))
        response = await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
        assert response.status_code == 202
        await run_pending(world, app_db, admin_db, resolver=resolve, verify=tls.client)
        [request] = secure.requests
        assert request.headers["host"] == f"hooks.test:{secure.port}"  # TLS and Host name the host, the socket the IP
        assert _json(request.body)["type"] == "webhook.test"
        [row] = await deliveries(admin_db, world.org.id)
        assert (row.status, row.kind) == ("succeeded", "test")

        # The same endpoint once its name resolves somewhere private, with the opt-in off: never contacted.
        strict = make_settings(webhook_allow_private_networks=False)
        again = await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
        assert again.status_code == 202
        async with worker_resources(strict, db=app_db, llm=pipelineutil.fake_llm().runtime) as res:
            pending = [row for row in await deliveries(admin_db, world.org.id) if row.status == "pending"]
            await webhook_delivery.deliver(
                res, world.org.id, pending[0].id, post=functools.partial(sender.post, resolver=resolve)
            )
        [second] = [row for row in await deliveries(admin_db, world.org.id) if row.id == pending[0].id]
        assert second.last_error is not None
        assert "blocked: hooks.test resolves to 127.0.0.1" in second.last_error
        assert len(secure.requests) == 1
    finally:
        await secure.stop()


async def test_retries_follow_the_schedule_then_fail(
    make_client: ClientFactory,
    admin_db: Database,
    app_db: Database,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    receiver.status = 500
    receiver.response_body = b"x" * 3000
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    frozen = freeze_clock(monkeypatch)
    await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
    await upload_and_process(world, make_client, app_db)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        await run_pending(world, app_db, admin_db)
        row = next(r for r in await deliveries(admin_db, world.org.id) if r.kind == "endpoint")
        assert row.attempts == attempt
        assert row.last_status_code == 500
        assert row.response_snippet == "x" * 1024
        if attempt < MAX_ATTEMPTS:
            assert row.status == "pending"
            assert row.next_attempt_at == frozen.now + RETRY_SCHEDULE[attempt - 1]
            frozen.advance(seconds=RETRY_SCHEDULE[attempt - 1].total_seconds())
    assert row.status == "failed"
    assert row.next_attempt_at is None
    jobs = await _jobs(admin_db, row.id)
    assert len(jobs) == MAX_ATTEMPTS  # one job per attempt, each scheduled at its time
    assert (await endpoint_row(admin_db, endpoint["id"])).consecutive_failures == 1  # tests never count


async def test_fifty_failed_deliveries_disable_the_endpoint(
    make_client: ClientFactory, admin_db: Database, app_db: Database, receiver: Receiver
) -> None:
    receiver.status = 500
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    await upload_and_process(world, make_client, app_db)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            update(WebhookEndpoint)
            .where(WebhookEndpoint.id == decode_public_id("whk", endpoint["id"]))
            .values(consecutive_failures=DISABLE_AFTER_FAILED_DELIVERIES - 1)
        )
        await session.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.organization_id == world.org.id)
            .values(attempts=MAX_ATTEMPTS - 1)  # its last attempt
        )
    await run_pending(world, app_db, admin_db)
    row = await endpoint_row(admin_db, endpoint["id"])
    assert (row.enabled, row.disabled_reason, row.consecutive_failures) == (False, "consecutive_failures", 50)
    async with admin_db.sessionmaker() as session:
        disabled = (
            await session.execute(
                select(AuditLogEntry).where(
                    AuditLogEntry.organization_id == world.org.id, AuditLogEntry.action == "webhook.endpoint_disabled"
                )
            )
        ).scalar_one()
    assert disabled.meta["failed_deliveries"] == 50

    receiver.status = 200
    before = len(receiver.requests)
    await upload_and_process(world, make_client, app_db)  # disabled: no delivery at all
    await run_pending(world, app_db, admin_db)
    assert len(receiver.requests) == before

    enabled = await world.client.patch(
        f"{API}/org/webhooks/{endpoint['id']}", json={"enabled": True}, headers=world.headers
    )
    assert (enabled.json()["enabled"], enabled.json()["consecutive_failures"]) == (True, 0)


async def test_redirects_and_disabled_or_deleted_endpoints(
    make_client: ClientFactory, admin_db: Database, app_db: Database, receiver: Receiver
) -> None:
    receiver.status = 302
    receiver.extra_headers = {"Location": "http://169.254.169.254/latest/meta-data"}
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    await upload_and_process(world, make_client, app_db)
    await run_pending(world, app_db, admin_db)
    [row] = await deliveries(admin_db, world.org.id)
    assert row.last_error is not None
    assert "not followed" in row.last_error
    assert len(receiver.requests) == 1

    await world.client.patch(f"{API}/org/webhooks/{endpoint['id']}", json={"enabled": False}, headers=world.headers)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(update(WebhookDelivery).where(WebhookDelivery.id == row.id).values(next_attempt_at=None))
    await run_pending(world, app_db, admin_db)
    [row] = await deliveries(admin_db, world.org.id)
    assert (row.status, row.last_error) == ("cancelled", "the endpoint is disabled")

    other = await world.create_endpoint(receiver.url("/other"))
    await world.client.post(f"{API}/org/webhooks/{other['id']}/test", headers=world.headers)
    await world.client.delete(f"{API}/org/webhooks/{other['id']}", headers=world.headers)
    await run_pending(world, app_db, admin_db)
    test_row = next(r for r in await deliveries(admin_db, world.org.id) if r.kind == "test")
    assert (test_row.status, test_row.endpoint_id, test_row.last_error) == (
        "cancelled",
        None,
        "the endpoint was deleted",
    )


async def test_resend_keeps_the_event_id(
    make_client: ClientFactory, admin_db: Database, app_db: Database, receiver: Receiver
) -> None:
    world = await make_world(make_client, admin_db)
    await world.create_endpoint(receiver.url())
    await upload_and_process(world, make_client, app_db)
    await run_pending(world, app_db, admin_db)
    log = (await world.client.get(f"{API}/org/webhooks/deliveries", headers=world.headers)).json()["data"]
    resent = await world.client.post(f"{API}/org/webhooks/deliveries/{log[0]['id']}/resend", headers=world.headers)
    assert resent.status_code == 202
    assert resent.json()["resend_of"] == log[0]["id"]
    assert resent.json()["event_id"] == log[0]["event_id"]
    await run_pending(world, app_db, admin_db)
    first, second = (_json(request.body) for request in receiver.requests)
    assert first["id"] == second["id"]  # receivers deduplicate on it
    page = (await world.client.get(f"{API}/org/webhooks/deliveries?limit=1", headers=world.headers)).json()
    assert page["has_more"] is True
    rest = await world.client.get(
        f"{API}/org/webhooks/deliveries?limit=1&cursor={page['next_cursor']}", headers=world.headers
    )
    assert [entry["id"] for entry in rest.json()["data"]] == [log[0]["id"]]


async def test_rotation_signs_with_both_secrets_for_24_hours(
    make_client: ClientFactory,
    admin_db: Database,
    app_db: Database,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    frozen = freeze_clock(monkeypatch)
    rotated = (
        await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/rotate-secret", headers=world.headers)
    ).json()
    assert rotated["secret"] != endpoint["secret"]
    assert rotated["previous_secret_expires_at"] is not None
    await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
    await run_pending(world, app_db, admin_db)
    request = receiver.requests[-1]
    header = request.headers["x-docextract-signature"]
    assert header.count("v1=") == 2
    for secret in (endpoint["secret"], rotated["secret"]):
        now = int(frozen.now.timestamp())
        assert verify(
            secret, timestamp=request.headers["x-docextract-timestamp"], signatures=header, body=request.body, now=now
        )

    frozen.advance(hours=24, seconds=1)
    assert (await login(world.client, world.user.email)).status_code == 200  # the session idled out meanwhile
    sent = await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
    assert sent.status_code == 202
    await run_pending(world, app_db, admin_db)
    assert len(receiver.requests) == 2
    later = receiver.requests[-1]
    assert later.headers["x-docextract-signature"].count("v1=") == 1
    now = int(frozen.now.timestamp())
    timestamp = later.headers["x-docextract-timestamp"]
    assert verify(
        rotated["secret"],
        timestamp=timestamp,
        signatures=later.headers["x-docextract-signature"],
        body=later.body,
        now=now,
    )
    assert not verify(
        endpoint["secret"],
        timestamp=timestamp,
        signatures=later.headers["x-docextract-signature"],
        body=later.body,
        now=now,
    )


async def test_a_per_request_webhook_url_replaces_the_default_endpoint(
    make_client: ClientFactory, admin_db: Database, app_db: Database
) -> None:
    default, other, override = [await Receiver().start() for _ in range(3)]
    try:
        world = await make_world(make_client, admin_db)
        default_endpoint = await world.create_endpoint(default.url())
        await world.create_endpoint(other.url())
        await upload_and_process(world, make_client, app_db, webhook_url=override.url("/per-request"))
        await run_pending(world, app_db, admin_db)
        assert default.requests == []
        assert len(other.requests) == 1
        [request] = override.requests
        assert request.path == "/per-request"
        assert verify(
            default_endpoint["secret"],  # signed with the default endpoint's secret (A.4)
            timestamp=request.headers["x-docextract-timestamp"],
            signatures=request.headers["x-docextract-signature"],
            body=request.body,
            now=int(clock.utcnow().timestamp()),
        )
        kinds = sorted(row.kind for row in await deliveries(admin_db, world.org.id))
        assert kinds == ["endpoint", "override"]
    finally:
        for server in (default, other, override):
            await server.stop()


async def test_upload_webhook_url_rules(make_client: ClientFactory, admin_db: Database, receiver: Receiver) -> None:
    world = await make_world(make_client, admin_db, allow_private=False)
    api = await make_client(app=world.app)
    document = pipelineutil.seed_document("born-digital")
    refused = await apiutil.upload(api, world.api_key, document, fields={"webhook_url": "https://10.0.0.1/hook"})
    assert refused.status_code == 400
    assert "private" in refused.json()["error"]["message"]
    no_default = await apiutil.upload(api, world.api_key, document, fields={"webhook_url": "https://hooks.example/in"})
    assert no_default.json()["error"]["code"] == "invalid_webhook_url"

    lan = await make_world(make_client, admin_db, allow_private=True)
    await lan.create_endpoint(receiver.url())
    accepted = await apiutil.upload(
        await make_client(app=lan.app), lan.api_key, document, fields={"webhook_url": receiver.url("/x")}
    )
    assert accepted.status_code == 202, accepted.text


# ---- storage and maintenance -------------------------------------------------------------------------


async def test_webhook_tables_are_isolated_and_secrets_rotate_with_the_master_key(
    make_client: ClientFactory, admin_db: Database, app_db: Database, receiver: Receiver
) -> None:
    first, second = await make_world(make_client, admin_db), await make_world(make_client, admin_db)
    for world in (first, second):
        endpoint = await world.create_endpoint(receiver.url())
        await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
    for table in ("webhook_endpoints", "webhook_deliveries"):
        async with tenant_session(app_db, first.org.id) as session:
            orgs = set((await session.execute(text(f"SELECT DISTINCT organization_id FROM {table}"))).scalars())
        assert orgs == {first.org.id}, table
        async with app_db.sessionmaker() as session:
            assert (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one() == 0, table
    status = await key_status(admin_db.engine, Keyring.from_settings(make_settings()))
    assert status.by_column["webhook_endpoints.secret_enc"]["current"] >= 2
    assert "webhook_endpoints.previous_secret_enc" in status.by_column


async def test_old_finished_deliveries_are_purged(
    make_client: ClientFactory, admin_db: Database, app_db: Database, receiver: Receiver
) -> None:
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    for _ in range(2):
        await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
    rows = await deliveries(admin_db, world.org.id)
    async with admin_db.sessionmaker() as session, session.begin():
        await session.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == rows[0].id)
            .values(status="succeeded", created_at=clock.utcnow() - timedelta(days=31))
        )
        await session.execute(
            update(WebhookDelivery)
            .where(WebhookDelivery.id == rows[1].id)
            .values(created_at=clock.utcnow() - timedelta(days=31))  # still pending: kept
        )
    async with app_db.sessionmaker() as session, session.begin():
        purged = (
            await session.execute(
                text("SELECT purge_old_webhook_deliveries(:before)"), {"before": clock.utcnow() - timedelta(days=30)}
            )
        ).scalar_one()
    assert purged >= 1
    assert [row.id for row in await deliveries(admin_db, world.org.id)] == [rows[1].id]


def test_cloud_mode_refuses_private_webhook_targets() -> None:
    with pytest.raises(ValueError, match="WEBHOOK_ALLOW_PRIVATE_NETWORKS"):
        make_settings(deployment_mode="cloud", webhook_allow_private_networks=True)


async def _jobs(admin_db: Database, delivery_id: uuid.UUID) -> list[Any]:
    async with admin_db.engine.connect() as connection:
        rows = await connection.execute(
            text("SELECT scheduled_at FROM procrastinate_jobs WHERE args->>'delivery_id' = :id ORDER BY id"),
            {"id": str(delivery_id)},
        )
        return list(rows)


async def test_a_real_worker_delivers(make_client: ClientFactory, admin_db: Database, receiver: Receiver) -> None:
    from docextract.queue.runner import run_worker

    async with admin_db.engine.begin() as connection:  # other tests' leftovers aren't this test's business
        await connection.execute(
            text("UPDATE procrastinate_jobs SET status = 'cancelled' WHERE status = 'todo' AND queue_name = 'webhooks'")
        )
    world = await make_world(make_client, admin_db)
    endpoint = await world.create_endpoint(receiver.url())
    await world.client.post(f"{API}/org/webhooks/{endpoint['id']}/test", headers=world.headers)
    await run_worker(
        world.settings, name="t", queues=["webhooks"], concurrency=1, wait=False, install_signal_handlers=False
    )
    assert [_json(request.body)["type"] for request in receiver.requests] == ["webhook.test"]
    [row] = await deliveries(admin_db, world.org.id)
    assert row.status == "succeeded"

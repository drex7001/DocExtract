"""Webhook events → deliveries (ARCHITECTURE.md §13, Appendix A.4; D-016, D-031). Call inside the caller's
tenant transaction: deliveries are written and their jobs deferred in the same transaction as the event's cause
(the pipeline's persist, an approval), so an event is never lost or sent for a change that rolled back.

Targets: every enabled endpoint subscribed to the event. An extraction uploaded with a per-request `webhook_url`
sends what the default endpoint would have received to that URL instead (same secret, same subscription).
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.extractions.models import Extraction
from docextract.ids import encode_public_id, uuid7
from docextract.queue.jobqueue import JobQueue, JobSpec
from docextract.security.envelope import Keyring
from docextract.webhooks.models import TEST_EVENT, WebhookDelivery, WebhookEndpoint

TASK_NAME = "webhooks.deliver"
QUEUE = "webhooks"
RETRY_SCHEDULE = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
)
MAX_ATTEMPTS = len(RETRY_SCHEDULE) + 1
DISABLE_AFTER_FAILED_DELIVERIES = 50
ROTATION_OVERLAP = timedelta(hours=24)
DELIVERY_RETENTION = timedelta(days=30)
MAX_ENDPOINTS_PER_ORG = 20
_PAYLOAD_ORDER = ("id", "type", "created_at", "data")
_DATA_ORDER = ("extraction_id", "status", "metadata")


def secret_context(endpoint_id: uuid.UUID) -> str:
    return f"webhook_endpoints.secret_enc:{endpoint_id}"


def previous_secret_context(endpoint_id: uuid.UUID) -> str:
    return f"webhook_endpoints.previous_secret_enc:{endpoint_id}"


def current_secret(keyring: Keyring, endpoint: WebhookEndpoint) -> str:
    return keyring.decrypt(endpoint.secret_enc, context=secret_context(endpoint.id)).decode()


def secrets_in_use(keyring: Keyring, endpoint: WebhookEndpoint, now: datetime) -> list[str]:
    """The current secret, plus the previous one during the 24 h after a rotation."""
    in_use = [current_secret(keyring, endpoint)]
    expires = endpoint.previous_secret_expires_at
    if endpoint.previous_secret_enc is not None and expires is not None and expires > now:
        in_use.append(
            keyring.decrypt(endpoint.previous_secret_enc, context=previous_secret_context(endpoint.id)).decode()
        )
    return in_use


def public_id(delivery: WebhookDelivery) -> str:
    return encode_public_id("whd", delivery.id)


def _ordered(value: dict[str, Any], order: tuple[str, ...]) -> dict[str, Any]:
    return {**{key: value[key] for key in order if key in value}, **{k: v for k, v in value.items() if k not in order}}


def body_of(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload in its documented key order (JSONB doesn't keep order); the same bytes on every attempt."""
    body = _ordered(payload, _PAYLOAD_ORDER)
    if isinstance(body.get("data"), dict):
        body["data"] = _ordered(body["data"], _DATA_ORDER)
    return body


def extraction_payload(event: str, extraction: Extraction, event_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    return {
        "id": encode_public_id("evt", event_id),
        "type": event,
        "created_at": now,
        "data": {
            "extraction_id": encode_public_id("ext", extraction.id),
            "status": extraction.status,
            "metadata": extraction.meta_data,
        },
    }


def _job(org_id: uuid.UUID, delivery_id: uuid.UUID, at: datetime | None = None) -> JobSpec:
    return JobSpec(
        task_name=TASK_NAME,
        queue=QUEUE,
        args={"org_id": str(org_id), "delivery_id": str(delivery_id)},
        scheduled_at=at,
    )


async def schedule(session: AsyncSession, job_queue: JobQueue, delivery: WebhookDelivery, at: datetime | None) -> None:
    await job_queue.defer_in_tx(session, _job(delivery.organization_id, delivery.id, at))


async def has_default_endpoint(session: AsyncSession) -> bool:
    """Whether the current organization has a default endpoint (a per-request `webhook_url` needs its secret)."""
    return bool((await session.execute(select(exists().where(WebhookEndpoint.is_default.is_(True))))).scalar())


async def _add(
    session: AsyncSession,
    job_queue: JobQueue,
    *,
    endpoint: WebhookEndpoint,
    kind: str,
    url: str,
    event: str,
    event_id: uuid.UUID,
    payload: dict[str, Any],
    now: datetime,
    extraction_id: uuid.UUID | None = None,
    resend_of: uuid.UUID | None = None,
) -> WebhookDelivery:
    delivery = WebhookDelivery(
        id=uuid7(),
        organization_id=endpoint.organization_id,
        endpoint_id=endpoint.id,
        extraction_id=extraction_id,
        kind=kind,
        url=url,
        event=event,
        event_id=event_id,
        payload=payload,
        status="pending",
        attempts=0,
        next_attempt_at=now,
        resend_of=resend_of,
        created_at=now,
    )
    session.add(delivery)
    await session.flush()
    await schedule(session, job_queue, delivery, None)
    return delivery


async def enqueue_extraction_event(
    session: AsyncSession, job_queue: JobQueue, *, extraction: Extraction, event: str, now: datetime
) -> list[WebhookDelivery]:
    """Deliveries of `event` for this extraction, in the caller's transaction (none without endpoints)."""
    endpoints = (
        (
            await session.execute(
                select(WebhookEndpoint)
                .where(WebhookEndpoint.enabled.is_(True), WebhookEndpoint.events.contains([event]))
                .order_by(WebhookEndpoint.created_at)
            )
        )
        .scalars()
        .all()
    )
    if not endpoints:
        return []
    event_id = uuid7()
    payload = extraction_payload(event, extraction, event_id, now)
    deliveries = []
    for endpoint in endpoints:
        override = endpoint.is_default and extraction.webhook_url is not None
        deliveries.append(
            await _add(
                session,
                job_queue,
                endpoint=endpoint,
                kind="override" if override else "endpoint",
                url=extraction.webhook_url if override and extraction.webhook_url else endpoint.url,
                event=event,
                event_id=event_id,
                payload=payload,
                now=now,
                extraction_id=extraction.id,
            )
        )
    return deliveries


async def send_test_event(
    session: AsyncSession, job_queue: JobQueue, endpoint: WebhookEndpoint, now: datetime
) -> WebhookDelivery:
    event_id = uuid7()
    payload = {
        "id": encode_public_id("evt", event_id),
        "type": TEST_EVENT,
        "created_at": now,
        "data": {"endpoint_id": encode_public_id("whk", endpoint.id), "message": "A test event from DocExtract."},
    }
    return await _add(
        session,
        job_queue,
        endpoint=endpoint,
        kind="test",
        url=endpoint.url,
        event=TEST_EVENT,
        event_id=event_id,
        payload=payload,
        now=now,
    )


async def resend(
    session: AsyncSession, job_queue: JobQueue, delivery: WebhookDelivery, endpoint: WebhookEndpoint, now: datetime
) -> WebhookDelivery:
    """A new delivery of the same event (same `evt_` id); to the endpoint's current URL unless it was a
    per-request override."""
    return await _add(
        session,
        job_queue,
        endpoint=endpoint,
        kind=delivery.kind,
        url=delivery.url if delivery.kind == "override" else endpoint.url,
        event=delivery.event,
        event_id=delivery.event_id,
        payload=delivery.payload,
        now=now,
        extraction_id=delivery.extraction_id,
        resend_of=delivery.id,
    )

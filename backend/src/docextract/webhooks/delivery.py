"""The `webhooks.deliver` task (ARCHITECTURE.md §13): one attempt of one delivery.

1. Read the delivery and its endpoint (short transaction). Not pending → nothing to do (a duplicate job).
   A deleted endpoint, or a disabled one (except for test events), cancels the delivery.
2. POST the signed body through the SSRF-safe sender (no transaction or row lock held meanwhile).
3. Record the attempt (second transaction, guarded by the attempt count so a duplicate job can't double
   count): success → `succeeded`; failure → the next attempt is scheduled +1 m, +5 m, +30 m, +2 h, +6 h
   (a new job, so the schedule is exact and visible in `next_attempt_at`), after the last one → `failed`.
   An endpoint whose deliveries fail 50 times in a row (retries exhausted each time) is disabled (D-031);
   any success resets the count. Per-request overrides and test events never count.

Delivery is at least once: a worker lost between steps 2 and 3 sends again. Receivers deduplicate on the
payload's `id` (the same across retries and resends).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import __version__, clock, jsonutil
from docextract.audit.service import record
from docextract.db.rls import tenant_session
from docextract.ids import encode_public_id
from docextract.logs import get_logger
from docextract.observability import metrics
from docextract.queue.resources import WorkerResources
from docextract.webhooks import sender
from docextract.webhooks.models import WebhookDelivery, WebhookEndpoint
from docextract.webhooks.service import (
    DISABLE_AFTER_FAILED_DELIVERIES,
    MAX_ATTEMPTS,
    RETRY_SCHEDULE,
    body_of,
    public_id,
    schedule,
    secrets_in_use,
)
from docextract.webhooks.signing import signature_header

log = get_logger("docextract.webhooks")

Post = Callable[..., Awaitable[sender.SendResult]]


def headers_for(delivery: WebhookDelivery, secrets: list[str], timestamp: int, body: bytes) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "User-Agent": f"DocExtract-Webhooks/{__version__}",
        "X-DocExtract-Event": delivery.event,
        "X-DocExtract-Delivery": public_id(delivery),
        "X-DocExtract-Timestamp": str(timestamp),
        "X-DocExtract-Signature": signature_header(secrets, timestamp, body),
    }


async def deliver(res: WorkerResources, org_id: uuid.UUID, delivery_id: uuid.UUID, *, post: Post = sender.post) -> None:
    now = clock.utcnow()
    async with tenant_session(res.db, org_id) as session:
        delivery = await session.get(WebhookDelivery, delivery_id)
        if delivery is None or delivery.status != "pending":
            return
        endpoint = await session.get(WebhookEndpoint, delivery.endpoint_id) if delivery.endpoint_id else None
        reason = None
        if endpoint is None:
            reason = "the endpoint was deleted"
        elif not endpoint.enabled and delivery.kind != "test":
            reason = "the endpoint is disabled"
        if reason is not None:
            delivery.status = "cancelled"
            delivery.next_attempt_at = None
            delivery.last_error = reason
            metrics.WEBHOOK_DELIVERIES.labels(delivery.event, "cancelled").inc()
            return
        assert endpoint is not None
        secrets = secrets_in_use(res.keyring, endpoint, now)
        body = jsonutil.dumps(body_of(delivery.payload))
        attempt = delivery.attempts + 1
        headers = headers_for(delivery, secrets, int(now.timestamp()), body)
        url, event = delivery.url, delivery.event

    result = await post(url, body, headers, allow_private=res.settings.webhook_allow_private_networks)
    metrics.WEBHOOK_LATENCY.observe(result.elapsed_ms / 1000)

    finished = clock.utcnow()
    async with tenant_session(res.db, org_id) as session:
        delivery = (
            await session.execute(select(WebhookDelivery).where(WebhookDelivery.id == delivery_id).with_for_update())
        ).scalar_one_or_none()
        if delivery is None or delivery.status != "pending" or delivery.attempts != attempt - 1:
            return  # handled by another run meanwhile
        endpoint = (
            await session.execute(
                select(WebhookEndpoint).where(WebhookEndpoint.id == delivery.endpoint_id).with_for_update()
            )
        ).scalar_one_or_none()
        delivery.attempts = attempt
        delivery.last_attempt_at = finished
        delivery.last_status_code = result.status_code
        delivery.last_error = result.error
        delivery.response_snippet = result.snippet
        delivery.response_ms = result.elapsed_ms
        counts = endpoint is not None and delivery.kind == "endpoint"
        if result.ok:
            delivery.status = "succeeded"
            delivery.delivered_at = finished
            delivery.next_attempt_at = None
            if counts and endpoint is not None:
                endpoint.consecutive_failures = 0
            outcome = "succeeded"
        elif attempt < MAX_ATTEMPTS:
            delivery.next_attempt_at = finished + RETRY_SCHEDULE[attempt - 1]
            await schedule(session, res.job_queue, delivery, delivery.next_attempt_at)
            outcome = "retrying"
        else:
            delivery.status = "failed"
            delivery.next_attempt_at = None
            outcome = "failed"
            if counts and endpoint is not None:
                endpoint.consecutive_failures += 1
                if endpoint.enabled and endpoint.consecutive_failures >= DISABLE_AFTER_FAILED_DELIVERIES:
                    await _disable(session, endpoint, finished)
    metrics.WEBHOOK_DELIVERIES.labels(event, outcome).inc()
    log_fields: dict[str, Any] = {
        "delivery": encode_public_id("whd", delivery_id),
        "webhook_event": event,
        "attempt": attempt,
        "outcome": outcome,
        "status_code": result.status_code,
    }
    if result.ok:
        log.info("webhook_delivered", **log_fields)
    else:
        log.warning("webhook_attempt_failed", error=result.error, **log_fields)


async def _disable(session: AsyncSession, endpoint: WebhookEndpoint, now: datetime) -> None:
    endpoint.enabled = False
    endpoint.disabled_at = now
    endpoint.disabled_reason = "consecutive_failures"
    endpoint.updated_at = now
    await record(
        session,
        "webhook.endpoint_disabled",
        organization_id=endpoint.organization_id,
        subject=encode_public_id("whk", endpoint.id),
        meta={"reason": "consecutive_failures", "failed_deliveries": endpoint.consecutive_failures},
    )
    log.warning(
        "webhook_endpoint_disabled",
        endpoint=encode_public_id("whk", endpoint.id),
        failed_deliveries=endpoint.consecutive_failures,
    )

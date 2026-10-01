"""Managing webhook endpoints and reading the delivery log (`/api/internal/org/webhooks`, `webhooks:manage`;
the dashboard's webhooks page arrives in M6). A new endpoint's secret is shown in the response; it can be
revealed again (audited) or rotated — the previous secret keeps signing for 24 hours (D-031). An
organization's first endpoint becomes its default one: per-request `webhook_url` overrides use its secret.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.billing.entitlements import entitlements
from docextract.config import Settings
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id, uuid7
from docextract.queue.jobqueue import JobQueue
from docextract.security.envelope import Keyring
from docextract.webhooks import service, ssrf
from docextract.webhooks.models import EVENTS, WebhookDelivery, WebhookEndpoint
from docextract.webhooks.signing import new_secret

router = APIRouter(prefix="/org/webhooks", tags=["webhooks"])

Manager = Annotated[OrgContext, Depends(require_permission(Permission.WEBHOOKS_MANAGE))]
Event = Literal["extraction.completed", "extraction.needs_review", "extraction.failed", "extraction.approved"]
DeliveryStatus = Literal["pending", "succeeded", "failed", "cancelled"]


class WebhookEndpointOut(BaseModel):
    id: str
    url: str
    description: str | None
    events: list[Event]
    enabled: bool
    is_default: bool
    consecutive_failures: int = Field(description="Failed deliveries in a row; 50 disable the endpoint.")
    disabled_at: datetime | None
    disabled_reason: Literal["manual", "consecutive_failures"] | None
    previous_secret_expires_at: datetime | None = Field(
        description="After a rotation, the previous secret still signs until then."
    )
    created_at: datetime
    updated_at: datetime


class WebhookSecret(BaseModel):
    secret: str = Field(description="The signing secret (`whsec_…`): HMAC-SHA256 key of `X-DocExtract-Signature`.")
    previous_secret_expires_at: datetime | None


class CreatedWebhookEndpoint(WebhookEndpointOut):
    secret: str = Field(description="The signing secret. It can be revealed again later (audited).")


class WebhookDeliveryOut(BaseModel):
    id: str
    endpoint_id: str | None
    extraction_id: str | None
    kind: Literal["endpoint", "override", "test"]
    url: str
    event: str
    event_id: str
    status: DeliveryStatus
    attempts: int
    next_attempt_at: datetime | None
    last_attempt_at: datetime | None
    last_status_code: int | None
    last_error: str | None
    response_ms: int | None
    resend_of: str | None
    created_at: datetime
    delivered_at: datetime | None


class WebhookDeliveryDetail(WebhookDeliveryOut):
    payload: dict[str, Any]
    response_snippet: str | None = Field(description="The first 1 KB of the last response body.")


class WebhookDeliveryPage(BaseModel):
    data: list[WebhookDeliveryOut]
    has_more: bool
    next_cursor: str | None


def _endpoint_out(row: WebhookEndpoint) -> WebhookEndpointOut:
    return WebhookEndpointOut(
        id=encode_public_id("whk", row.id),
        url=row.url,
        description=row.description,
        events=[event for event in EVENTS if event in row.events],  # type: ignore[misc]
        enabled=row.enabled,
        is_default=row.is_default,
        consecutive_failures=row.consecutive_failures,
        disabled_at=row.disabled_at,
        disabled_reason=row.disabled_reason,  # type: ignore[arg-type]
        previous_secret_expires_at=row.previous_secret_expires_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _delivery_out(row: WebhookDelivery) -> dict[str, Any]:
    return {
        "id": service.public_id(row),
        "endpoint_id": encode_public_id("whk", row.endpoint_id) if row.endpoint_id else None,
        "extraction_id": encode_public_id("ext", row.extraction_id) if row.extraction_id else None,
        "kind": row.kind,
        "url": row.url,
        "event": row.event,
        "event_id": encode_public_id("evt", row.event_id),
        "status": row.status,
        "attempts": row.attempts,
        "next_attempt_at": row.next_attempt_at,
        "last_attempt_at": row.last_attempt_at,
        "last_status_code": row.last_status_code,
        "last_error": row.last_error,
        "response_ms": row.response_ms,
        "resend_of": encode_public_id("whd", row.resend_of) if row.resend_of else None,
        "created_at": row.created_at,
        "delivered_at": row.delivered_at,
    }


def _decode(prefix: str, value: str, what: str) -> uuid.UUID:
    try:
        return decode_public_id(prefix, value)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", f"{what} not found.") from None


async def _endpoint(session: AsyncSession, endpoint_id: str, *, lock: bool = False) -> WebhookEndpoint:
    query = select(WebhookEndpoint).where(WebhookEndpoint.id == _decode("whk", endpoint_id, "Webhook endpoint"))
    row = (await session.execute(query.with_for_update() if lock else query)).scalar_one_or_none()
    if row is None:
        raise APIError(404, "not_found", "Webhook endpoint not found.")
    return row


async def _checked_url(request: Request, url: str) -> str:
    """https, no credentials, and every address the host resolves to allowed (re-checked on every send)."""
    settings: Settings = request.app.state.settings
    allow_private = settings.webhook_allow_private_networks
    try:
        target = ssrf.parse_target(url, allow_private=allow_private)
        ssrf.checked_addresses(target.host, await ssrf.resolve(target.host, target.port), allow_private=allow_private)
    except ssrf.BlockedTargetError as exc:
        raise APIError(400, "invalid_webhook_url", f"The URL {exc}.", field="url") from None
    return url.strip()


def _events(events: list[Event]) -> list[str]:
    chosen: list[str] = [event for event in EVENTS if event in events]
    if not chosen:
        raise APIError(400, "invalid_request", "Choose at least one event.", field="events")
    return chosen


async def _make_default(session: AsyncSession, endpoint: WebhookEndpoint) -> None:
    await session.execute(
        update(WebhookEndpoint)
        .where(WebhookEndpoint.is_default.is_(True), WebhookEndpoint.id != endpoint.id)
        .values(is_default=False)
    )
    await session.flush()
    endpoint.is_default = True


# ---- delivery log (declared before /{endpoint_id} so "deliveries" is not taken for an id) -----------------


@router.get("/deliveries", operation_id="listWebhookDeliveries")
async def list_deliveries(
    org: Manager,
    endpoint: Annotated[str | None, Query(description="Only this endpoint (`whk_…`).")] = None,
    status: DeliveryStatus | None = None,
    event: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    cursor: Annotated[str | None, Query(description="`next_cursor` of the previous page.")] = None,
) -> WebhookDeliveryPage:
    """Newest first."""
    query = select(WebhookDelivery)
    if endpoint is not None:
        query = query.where(WebhookDelivery.endpoint_id == _decode("whk", endpoint, "Webhook endpoint"))
    if status is not None:
        query = query.where(WebhookDelivery.status == status)
    if event is not None:
        query = query.where(WebhookDelivery.event == event)
    if cursor is not None:
        try:
            query = query.where(WebhookDelivery.id < decode_public_id("whd", cursor))
        except InvalidPublicIdError:
            raise APIError(400, "invalid_request", "`cursor` is not a valid cursor.") from None
    async with org.session() as session:
        rows = list((await session.execute(query.order_by(WebhookDelivery.id.desc()).limit(limit + 1))).scalars())
    page = rows[:limit]
    return WebhookDeliveryPage(
        data=[WebhookDeliveryOut(**_delivery_out(row)) for row in page],
        has_more=len(rows) > limit,
        next_cursor=service.public_id(page[-1]) if len(rows) > limit else None,
    )


@router.get("/deliveries/{delivery_id}", operation_id="getWebhookDelivery")
async def get_delivery(delivery_id: str, org: Manager) -> WebhookDeliveryDetail:
    async with org.session() as session:
        row = await session.get(WebhookDelivery, _decode("whd", delivery_id, "Delivery"))
    if row is None:
        raise APIError(404, "not_found", "Delivery not found.")
    return WebhookDeliveryDetail(
        **_delivery_out(row), payload=service.body_of(row.payload), response_snippet=row.response_snippet
    )


@router.post("/deliveries/{delivery_id}/resend", status_code=202, operation_id="resendWebhookDelivery")
async def resend_delivery(delivery_id: str, request: Request, org: Manager) -> WebhookDeliveryOut:
    """Send the same event again (same `evt_` id) as a new delivery."""
    job_queue: JobQueue = request.app.state.job_queue
    async with org.session() as session:
        row = await session.get(WebhookDelivery, _decode("whd", delivery_id, "Delivery"))
        if row is None:
            raise APIError(404, "not_found", "Delivery not found.")
        endpoint = await session.get(WebhookEndpoint, row.endpoint_id) if row.endpoint_id else None
        if endpoint is None:
            raise APIError(400, "invalid_request", "The endpoint of this delivery was deleted.")
        if not endpoint.enabled and row.kind != "test":
            raise APIError(400, "invalid_request", "The endpoint is disabled. Enable it first.")
        new = await service.resend(session, job_queue, row, endpoint, clock.utcnow())
        await record(
            session,
            "webhook.delivery_resent",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=service.public_id(new),
            meta={"resend_of": delivery_id, "event": row.event},
            ip=client_ip(request),
        )
    return WebhookDeliveryOut(**_delivery_out(new))


# ---- endpoints ---------------------------------------------------------------------------------------


@router.get("", operation_id="listWebhookEndpoints")
async def list_endpoints(org: Manager) -> list[WebhookEndpointOut]:
    async with org.session() as session:
        rows = (await session.execute(select(WebhookEndpoint).order_by(WebhookEndpoint.created_at))).scalars().all()
    return [_endpoint_out(row) for row in rows]


class CreateWebhookEndpointIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=200)
    events: list[Event] = Field(default_factory=lambda: list(EVENTS))  # type: ignore[arg-type]
    is_default: bool | None = Field(
        default=None, description="Default: true for the organization's first endpoint, else false."
    )


@router.post("", status_code=201, operation_id="createWebhookEndpoint")
async def create_endpoint(body: CreateWebhookEndpointIn, request: Request, org: Manager) -> CreatedWebhookEndpoint:
    url = await _checked_url(request, body.url)
    events = _events(body.events)
    keyring: Keyring = request.app.state.keyring
    now = clock.utcnow()
    secret = new_secret()
    endpoint_id = uuid7()
    async with org.session() as session:
        (await entitlements(session, request.app.state.settings, org.org_id)).require("webhooks")
        count = (await session.execute(select(func.count()).select_from(WebhookEndpoint))).scalar_one()
        if count >= service.MAX_ENDPOINTS_PER_ORG:
            raise APIError(400, "invalid_request", f"At most {service.MAX_ENDPOINTS_PER_ORG} webhook endpoints.")
        has_default = await service.has_default_endpoint(session)
        row = WebhookEndpoint(
            id=endpoint_id,
            organization_id=org.org_id,
            url=url,
            description=(body.description or "").strip() or None,
            events=events,
            enabled=True,
            is_default=False,
            secret_enc=keyring.encrypt(secret.encode(), context=service.secret_context(endpoint_id)),
            created_by=org.user_id,
            created_at=now,
            updated_at=now,
        )
        session.add(row)
        await session.flush()
        if body.is_default or (body.is_default is None and not has_default):
            await _make_default(session, row)
        await record(
            session,
            "webhook.endpoint_created",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=encode_public_id("whk", row.id),
            meta={"url": url, "events": events, "is_default": row.is_default},
            ip=client_ip(request),
        )
    return CreatedWebhookEndpoint(**_endpoint_out(row).model_dump(), secret=secret)


@router.get("/{endpoint_id}", operation_id="getWebhookEndpoint")
async def get_endpoint(endpoint_id: str, org: Manager) -> WebhookEndpointOut:
    async with org.session() as session:
        return _endpoint_out(await _endpoint(session, endpoint_id))


class UpdateWebhookEndpointIn(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    description: str | None = Field(default=None, max_length=200)
    events: list[Event] | None = None
    enabled: bool | None = Field(default=None, description="Enabling again resets the failure count.")
    is_default: bool | None = None


@router.patch("/{endpoint_id}", operation_id="updateWebhookEndpoint")
async def update_endpoint(
    endpoint_id: str, body: UpdateWebhookEndpointIn, request: Request, org: Manager
) -> WebhookEndpointOut:
    changes = body.model_dump(exclude_unset=True)
    url = await _checked_url(request, body.url) if body.url is not None else None
    now = clock.utcnow()
    async with org.session() as session:
        row = await _endpoint(session, endpoint_id, lock=True)
        if url is not None:
            row.url = url
        if "description" in changes:
            row.description = (body.description or "").strip() or None
        if body.events is not None:
            row.events = _events(body.events)
        if body.enabled is True and not row.enabled:
            (await entitlements(session, request.app.state.settings, org.org_id)).require("webhooks")
            row.enabled, row.consecutive_failures, row.disabled_at, row.disabled_reason = True, 0, None, None
        elif body.enabled is False and row.enabled:
            row.enabled, row.disabled_at, row.disabled_reason = False, now, "manual"
        if body.is_default is True and not row.is_default:
            await _make_default(session, row)
        elif body.is_default is False:
            row.is_default = False
        row.updated_at = now
        await record(
            session,
            "webhook.endpoint_updated",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=endpoint_id,
            meta={key: value for key, value in changes.items() if key != "description"},
            ip=client_ip(request),
        )
        return _endpoint_out(row)


@router.delete("/{endpoint_id}", operation_id="deleteWebhookEndpoint")
async def delete_endpoint(endpoint_id: str, request: Request, org: Manager) -> Done:
    """Pending deliveries to it are cancelled when their turn comes."""
    async with org.session() as session:
        row = await _endpoint(session, endpoint_id, lock=True)
        await session.delete(row)
        await record(
            session,
            "webhook.endpoint_deleted",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=endpoint_id,
            meta={"url": row.url},
            ip=client_ip(request),
        )
    return Done()


@router.get("/{endpoint_id}/secret", operation_id="revealWebhookSecret")
async def reveal_secret(endpoint_id: str, request: Request, org: Manager) -> WebhookSecret:
    keyring: Keyring = request.app.state.keyring
    async with org.session() as session:
        row = await _endpoint(session, endpoint_id)
        await record(
            session,
            "webhook.secret_revealed",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=endpoint_id,
            ip=client_ip(request),
        )
        return WebhookSecret(
            secret=service.current_secret(keyring, row), previous_secret_expires_at=row.previous_secret_expires_at
        )


@router.post("/{endpoint_id}/rotate-secret", operation_id="rotateWebhookSecret")
async def rotate_secret(endpoint_id: str, request: Request, org: Manager) -> WebhookSecret:
    """A new secret signs from now on; the previous one also signs for the next 24 hours."""
    keyring: Keyring = request.app.state.keyring
    now = clock.utcnow()
    secret = new_secret()
    async with org.session() as session:
        row = await _endpoint(session, endpoint_id, lock=True)
        previous = service.current_secret(keyring, row)
        row.previous_secret_enc = keyring.encrypt(previous.encode(), context=service.previous_secret_context(row.id))
        row.previous_secret_expires_at = now + service.ROTATION_OVERLAP
        row.secret_enc = keyring.encrypt(secret.encode(), context=service.secret_context(row.id))
        row.updated_at = now
        await record(
            session,
            "webhook.secret_rotated",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=endpoint_id,
            ip=client_ip(request),
        )
        return WebhookSecret(secret=secret, previous_secret_expires_at=row.previous_secret_expires_at)


@router.post("/{endpoint_id}/test", status_code=202, operation_id="sendWebhookTestEvent")
async def send_test(endpoint_id: str, request: Request, org: Manager) -> WebhookDeliveryOut:
    """Queue a `webhook.test` event to this endpoint (also when it is disabled or not subscribed)."""
    job_queue: JobQueue = request.app.state.job_queue
    async with org.session() as session:
        row = await _endpoint(session, endpoint_id)
        delivery = await service.send_test_event(session, job_queue, row, clock.utcnow())
        await record(
            session,
            "webhook.test_sent",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=endpoint_id,
            ip=client_ip(request),
        )
    return WebhookDeliveryOut(**_delivery_out(delivery))

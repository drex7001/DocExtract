"""Audit-log export (`GET /api/internal/org/audit-log/export`; `audit:read`, feature `audit_export`; M10, D-041): the
organization's audit entries in a date range (UTC, `to` exclusive; at most 366 days) as CSV (UTF-8 with a BOM, cells
guarded against formula injection) or JSON Lines, oldest first, streamed in keyset batches of 1,000 so a large log never
sits in memory. The export itself is audited (`audit_log.exported`)."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from docextract import clock, jsonutil
from docextract.audit.models import AuditLogEntry
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip
from docextract.auth.models import User
from docextract.auth.permissions import Permission
from docextract.auth.service import user_public_id
from docextract.errors import APIError
from docextract.extractions.export import csv_chunk
from docextract.ids import encode_public_id
from docextract_ee.deps import feature_org

router = APIRouter(prefix="/org/audit-log", tags=["audit"])

Reader = Annotated[OrgContext, Depends(feature_org("audit_export", Permission.AUDIT_READ))]
BATCH = 1000
MAX_DAYS = 366
COLUMNS = ["id", "created_at", "action", "actor_user_id", "actor_email", "actor_api_key_id", "subject", "ip", "meta"]


def _row(entry: AuditLogEntry, email: str | None) -> dict[str, Any]:
    return {
        "id": encode_public_id("aud", entry.id),
        "created_at": entry.created_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "action": entry.action,
        "actor_user_id": user_public_id(entry.actor_user_id) if entry.actor_user_id else None,
        "actor_email": email,
        "actor_api_key_id": encode_public_id("key", entry.actor_api_key_id) if entry.actor_api_key_id else None,
        "subject": entry.subject,
        "ip": entry.ip,
        "meta": entry.meta or {},
    }


async def _batches(org: OrgContext, start: datetime, end: datetime) -> AsyncIterator[list[dict[str, Any]]]:
    after: uuid.UUID | None = None
    while True:
        query = (
            select(AuditLogEntry, User.email)
            .outerjoin(User, User.id == AuditLogEntry.actor_user_id)
            .where(
                AuditLogEntry.organization_id == org.org_id,
                AuditLogEntry.created_at >= start,
                AuditLogEntry.created_at < end,
            )
            .order_by(AuditLogEntry.id)
            .limit(BATCH)
        )
        if after is not None:
            query = query.where(AuditLogEntry.id > after)
        async with org.session() as session:
            rows = (await session.execute(query)).all()
        if not rows:
            return
        yield [_row(entry, email) for entry, email in rows]
        if len(rows) < BATCH:
            return
        after = rows[-1][0].id


@router.get("/export", operation_id="exportAuditLog", response_class=StreamingResponse)
async def export_audit_log(
    request: Request,
    org: Reader,
    date_from: Annotated[date, Query(alias="from", description="First day (UTC), inclusive.")],
    date_to: Annotated[date, Query(alias="to", description="Last day (UTC), inclusive.")],
    fmt: Annotated[Literal["csv", "jsonl"], Query(alias="format")] = "csv",
) -> StreamingResponse:
    """The audit log of a date range as a download (CSV or JSON Lines)."""
    if date_to < date_from:
        raise APIError(400, "invalid_request", "`to` is before `from`.", field="to")
    if (date_to - date_from).days >= MAX_DAYS:
        raise APIError(400, "invalid_request", f"Export at most {MAX_DAYS} days at a time.", field="to")
    start = datetime.combine(date_from, time.min, tzinfo=UTC)
    end = datetime.combine(date_to, time.min, tzinfo=UTC) + timedelta(days=1)
    async with org.session() as session:
        await record(
            session,
            "audit_log.exported",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            meta={"from": date_from.isoformat(), "to": date_to.isoformat(), "format": fmt},
            ip=client_ip(request),
        )

    async def body() -> AsyncIterator[bytes]:
        first = True
        if fmt == "csv":
            yield csv_chunk([COLUMNS], first=True)
            first = False
        async for rows in _batches(org, start, end):
            if fmt == "csv":
                cells = [
                    [row[column] if column != "meta" else jsonutil.dumps(row["meta"]).decode() for column in COLUMNS]
                    for row in rows
                ]
                yield csv_chunk(cells, first=first)
            else:
                yield b"".join(jsonutil.dumps(row) + b"\n" for row in rows)
            first = False

    stamp = clock.utcnow().strftime("%Y%m%d")
    name = f"audit-log-{org.slug}-{date_from:%Y%m%d}-{date_to:%Y%m%d}-{stamp}.{fmt}"
    media = "text/csv; charset=utf-8" if fmt == "csv" else "application/x-ndjson"
    return StreamingResponse(
        body(),
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )

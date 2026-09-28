"""The organization's audit log (`/api/internal/org/audit-log`), newest first, cursor-paginated."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select

from docextract.audit.models import AuditLogEntry
from docextract.auth.deps import OrgContext, require_permission
from docextract.auth.models import User
from docextract.auth.permissions import Permission
from docextract.auth.service import user_public_id
from docextract.errors import APIError
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id

router = APIRouter(prefix="/org/audit-log", tags=["audit"])


class AuditActor(BaseModel):
    user_id: str | None = None
    user_email: str | None = None  # absent once the user left the organization
    api_key_id: str | None = None


class AuditEntryOut(BaseModel):
    id: str
    action: str
    subject: str | None
    meta: dict[str, Any]
    ip: str | None
    actor: AuditActor
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntryOut]
    next_cursor: str | None


@router.get("", operation_id="listAuditLog")
async def list_audit_log(
    org: Annotated[OrgContext, Depends(require_permission(Permission.AUDIT_READ))],
    cursor: Annotated[str | None, Query(description="`next_cursor` of the previous page")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AuditPage:
    query = (
        select(AuditLogEntry, User.email)
        .outerjoin(User, User.id == AuditLogEntry.actor_user_id)
        .where(AuditLogEntry.organization_id == org.org_id)
        .order_by(AuditLogEntry.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        try:
            query = query.where(AuditLogEntry.id < decode_public_id("aud", cursor))
        except InvalidPublicIdError:
            raise APIError(400, "invalid_request", "Invalid cursor.") from None
    async with org.session() as session:
        rows = (await session.execute(query)).all()
    items = [
        AuditEntryOut(
            id=encode_public_id("aud", entry.id),
            action=entry.action,
            subject=entry.subject,
            meta=entry.meta,
            ip=entry.ip,
            actor=AuditActor(
                user_id=user_public_id(entry.actor_user_id) if entry.actor_user_id else None,
                user_email=email,
                api_key_id=encode_public_id("key", entry.actor_api_key_id) if entry.actor_api_key_id else None,
            ),
            created_at=entry.created_at,
        )
        for entry, email in rows[:limit]
    ]
    return AuditPage(items=items, next_cursor=items[-1].id if len(rows) > limit else None)

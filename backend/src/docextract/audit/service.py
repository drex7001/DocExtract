"""Writing audit entries. Core INSERT without RETURNING: user-level rows (no org) are insert-only for
the app role and could not be read back (migration 0002)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.audit.models import AuditLogEntry
from docextract.ids import uuid7


async def record(
    session: AsyncSession,
    action: str,
    *,
    organization_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None = None,
    actor_api_key_id: uuid.UUID | None = None,
    subject: str | None = None,
    meta: dict[str, Any] | None = None,
    ip: str | None = None,
) -> None:
    await session.execute(
        insert(AuditLogEntry).values(
            id=uuid7(),
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            actor_api_key_id=actor_api_key_id,
            action=action,
            subject=subject,
            meta=meta or {},
            ip=ip,
            created_at=clock.utcnow(),
        )
    )

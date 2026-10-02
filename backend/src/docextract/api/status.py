"""Public service status (ARCHITECTURE.md §18 "degraded modes"): `GET /api/internal/status`, no sign-in, shown on the
SPA's `/status` page and pollable by status-page services.

Extraction is **degraded** when every entry of the platform's `extract` route is unavailable — its circuit breaker
open (and not yet due for a probe) or the operator's kill-switch on (`provider_health`). Uploads are still accepted
and queued then; nothing is lost, documents just wait (§18). The answer is cached for a few seconds per process, so
polling costs one small query per interval. It names no providers or models.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from docextract import clock
from docextract.db.engine import Database
from docextract.llm.config import LLMStatus
from docextract.llm.models import ProviderHealth

router = APIRouter()

CACHE_S = 10.0
ComponentStatus = Literal["operational", "degraded"]


class StatusResponse(BaseModel):
    status: ComponentStatus = Field(description="`degraded` when any component is.")
    api: ComponentStatus = Field(description="Uploads and reads (this answer comes from the API).")
    extraction: ComponentStatus = Field(
        description="`degraded`: no LLM provider is available right now; uploads are accepted and processed once one "
        "is back."
    )
    checked_at: datetime


async def extraction_available(db: Database, entries: tuple[tuple[str, str], ...], now: datetime) -> bool:
    if not entries:
        return True
    async with db.sessionmaker() as session:
        rows = (
            await session.execute(select(ProviderHealth).where(ProviderHealth.provider.in_({p for p, _ in entries})))
        ).scalars()
        health = {(row.provider, row.model): row for row in rows}
    for entry in entries:
        row = health.get(entry)
        if row is None:
            return True  # never failed
        if row.forced_open:
            continue
        if row.state != "open" or row.open_until is None or row.open_until <= now:
            return True  # closed, probing, or due for a probe
    return False


@router.get("/status", operation_id="getStatus")
async def get_status(request: Request) -> StatusResponse:
    state = request.app.state
    cached: tuple[float, StatusResponse] | None = getattr(state, "status_cache", None)
    if cached is not None and time.monotonic() - cached[0] < CACHE_S:
        return cached[1]
    llm: LLMStatus = state.llm_status
    now = clock.utcnow()
    extraction: ComponentStatus = (
        "operational" if await extraction_available(state.db, llm.extract_entries, now) else "degraded"
    )
    answer = StatusResponse(
        status="operational" if extraction == "operational" else "degraded",
        api="operational",
        extraction=extraction,
        checked_at=now,
    )
    state.status_cache = (time.monotonic(), answer)
    return answer

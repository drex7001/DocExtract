"""Liveness and readiness (ARCHITECTURE.md §18). Not part of either OpenAPI spec."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from sqlalchemy import text
from starlette.responses import Response

from docextract.logs import get_logger
from docextract.responses import DecimalJSONResponse

router = APIRouter(include_in_schema=False)
log = get_logger("docextract.health")


@router.get("/healthz")
async def healthz() -> Response:
    """Liveness: the process is serving requests."""
    return DecimalJSONResponse({"status": "ok"})


@router.get("/readyz")
async def readyz(request: Request) -> Response:
    """Readiness: the database and object storage are reachable (ARCHITECTURE.md §18)."""
    checks: dict[str, str] = {}
    try:
        async with asyncio.timeout(3):
            async with request.app.state.db.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # any failure means "not ready"; details go to the log, not the client
        log.warning("readiness_check_failed", check="database", error=str(exc))
        checks["database"] = "unavailable"
    try:
        async with asyncio.timeout(3):
            await request.app.state.blob_store.ping()
        checks["storage"] = "ok"
    except Exception as exc:
        log.warning("readiness_check_failed", check="storage", error=str(exc))
        checks["storage"] = "unavailable"
    ready = all(value == "ok" for value in checks.values())
    return DecimalJSONResponse(
        {"status": "ok" if ready else "unavailable", "checks": checks}, status_code=200 if ready else 503
    )

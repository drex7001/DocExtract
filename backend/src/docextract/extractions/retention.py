"""Retention purge (ARCHITECTURE.md §8.3, D-033): an extraction older than its organization's
`retention_days` (default 30; `null` keeps documents forever on self-host) loses its stored files and
result data; the metadata row, usage and audit trail stay, and `purged_at` says when.

Runs hourly on the maintenance queue as the app role: a SECURITY DEFINER function lists the due
extractions across organizations (ids only, migration 0006), each is then handled in its own tenant
transaction. Order per extraction: detach the files (`storage_key` → NULL, so no re-run can start),
delete them, then null the results and set `purged_at`. If storage fails in between, the extraction is
still due (no `purged_at`) and the next run finishes it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select, text

from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions import actions
from docextract.extractions.models import RUNNING_STATUSES, Extraction
from docextract.logs import get_logger
from docextract.storage.base import StorageUnavailableError
from docextract.storage.byo import StoreResolver
from docextract.storage.keys import extraction_prefix

log = get_logger("docextract.retention")

RETENTION_DEFAULT_DAYS = 30
RETENTION_MAX_DAYS = 3650
BATCH = 200
MAX_PER_RUN = 2000


def configured_days(settings: dict[str, Any]) -> int | None:
    """The retention period an organization chose (default 30); None: kept forever."""
    if "retention_days" not in settings:
        return RETENTION_DEFAULT_DAYS
    value = settings["retention_days"]
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return min(max(value, 1), RETENTION_MAX_DAYS)
    return RETENTION_DEFAULT_DAYS


def retention_days(settings: dict[str, Any], cap: int | None = None) -> int | None:
    """The retention period in force: the organization's choice, at most the plan's `retention_days` (`cap`,
    with billing; Free keeps documents 7 days). Mirrors the SQL of `retention_due_extractions()`."""
    days = configured_days(settings)
    if cap is None:
        return days
    return cap if days is None else min(days, cap)


async def _due(db: Database, now: datetime, limit: int, apply_plans: bool) -> list[tuple[uuid.UUID, uuid.UUID]]:
    async with db.sessionmaker() as session, session.begin():
        rows = (
            await session.execute(
                text(
                    "SELECT organization_id, extraction_id "
                    "FROM retention_due_extractions(:days, :now, :limit, :apply_plans)"
                ),
                {"days": RETENTION_DEFAULT_DAYS, "now": now, "limit": limit, "apply_plans": apply_plans},
            )
        ).all()
    return [(row.organization_id, row.extraction_id) for row in rows]


class ByoStorageUnavailableError(StorageUnavailableError):
    """An organization's own bucket failed: skip its documents this run, keep purging the others."""


async def purge_one(
    db: Database, stores: StoreResolver, org_id: uuid.UUID, extraction_id: uuid.UUID, now: datetime
) -> bool:
    async with tenant_session(db, org_id) as session:
        extraction = (
            await session.execute(select(Extraction).where(Extraction.id == extraction_id).with_for_update())
        ).scalar_one_or_none()
        if (
            extraction is None
            or extraction.deleted_at is not None
            or extraction.purged_at is not None
            or extraction.status in RUNNING_STATUSES  # re-run since it was listed
        ):
            return False
        extraction.storage_key = None
        config_id = extraction.storage_config_id
        try:
            store = await stores.get(session, config_id)
        except StorageUnavailableError as exc:
            raise ByoStorageUnavailableError(str(exc)) from exc
    try:
        await store.delete_prefix(extraction_prefix(org_id, extraction_id))
    except StorageUnavailableError as exc:
        if config_id is not None:
            raise ByoStorageUnavailableError(str(exc)) from exc
        raise
    async with tenant_session(db, org_id) as session:
        extraction = (
            await session.execute(select(Extraction).where(Extraction.id == extraction_id).with_for_update())
        ).scalar_one_or_none()
        if extraction is None or extraction.deleted_at is not None:
            return False
        await actions.mark_purged(session, extraction, now)
    return True


async def purge_expired(db: Database, stores: StoreResolver, *, now: datetime, apply_plans: bool = False) -> int:
    """Purge what is due, up to `MAX_PER_RUN` extractions; stops early when the platform storage is unavailable (an
    organization's own bucket failing only skips that organization this run). With billing (`apply_plans`) the
    plans' retention limits apply too."""
    purged = 0
    skipped: set[uuid.UUID] = set()
    while purged < MAX_PER_RUN:
        due = [(org, ext) for org, ext in await _due(db, now, BATCH, apply_plans) if org not in skipped]
        if not due:
            break
        progressed = 0
        for org_id, extraction_id in due:
            if org_id in skipped:
                continue
            try:
                if await purge_one(db, stores, org_id, extraction_id, now):
                    purged += 1
                    progressed += 1
            except ByoStorageUnavailableError as exc:
                log.error("retention_byo_storage_unavailable", org_id=str(org_id), error=str(exc))
                skipped.add(org_id)
            except StorageUnavailableError as exc:
                log.error("retention_storage_unavailable", error=str(exc), purged=purged)
                return purged
        if progressed == 0 or len(due) < BATCH:
            break
    if purged:
        log.info("retention_purged", count=purged)
    return purged

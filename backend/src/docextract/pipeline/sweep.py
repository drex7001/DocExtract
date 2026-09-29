"""Orphan-blob sweep (D-020): storage folders `org_<id>/ext_<id>/` whose extraction does not exist or was
deleted. They come from an upload whose own cleanup failed, or pages written by a run that finished
after a delete. Folders are walked two levels deep (no object listing); an extraction id is a UUIDv7,
so its age is known without reading anything, and folders younger than an hour (an upload still in
flight) are left alone. Liveness is checked through `live_extraction_ids()` (SECURITY DEFINER, ids
only), so no admin connection is needed.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import text

from docextract.db.engine import Database
from docextract.ids import InvalidPublicIdError, decode_public_id, uuid7_timestamp_ms
from docextract.logs import get_logger
from docextract.storage.base import BlobStore

log = get_logger("docextract.pipeline.sweep")

MIN_AGE = timedelta(hours=1)
_BATCH = 500


async def live_ids(db: Database, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    live: set[uuid.UUID] = set()
    async with db.engine.connect() as connection:
        for start in range(0, len(ids), _BATCH):
            rows = await connection.execute(
                text("SELECT live_extraction_ids(CAST(:ids AS uuid[]))"), {"ids": ids[start : start + _BATCH]}
            )
            live.update(row[0] for row in rows)
    return live


async def sweep_orphans(db: Database, store: BlobStore, *, now: datetime) -> int:
    """Delete orphaned extraction folders; returns how many objects were removed."""
    cutoff_ms = int((now - MIN_AGE).timestamp() * 1000)
    removed = 0
    folders = 0
    for org_folder in await store.list_folders(""):
        if not org_folder.startswith("org_"):
            continue
        candidates: dict[uuid.UUID, str] = {}
        for folder in await store.list_folders(org_folder):
            try:
                extraction_id = decode_public_id("ext", folder[len(org_folder) :].rstrip("/"))
            except InvalidPublicIdError:
                continue
            if uuid7_timestamp_ms(extraction_id) < cutoff_ms:
                candidates[extraction_id] = folder
        if not candidates:
            continue
        live = await live_ids(db, list(candidates))
        for extraction_id, folder in candidates.items():
            if extraction_id not in live:
                count = await store.delete_prefix(folder)
                removed += count
                folders += count > 0
    if folders:
        log.warning("orphan_blobs_removed", folders=folders, objects=removed)
    return removed

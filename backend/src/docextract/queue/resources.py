"""Per-process resources for task code: settings, the app-role database, the email backend, the
platform blob store.

Opened by `run_worker` for the lifetime of a worker (including the embedded worker of `docextract
all`). Task functions call `resources()`; tests open `worker_resources()` themselves.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from docextract.config import Settings
from docextract.db.engine import Database, app_database
from docextract.email.backends import EmailBackend, backend_for
from docextract.security.envelope import Keyring
from docextract.storage import BlobStore, open_blob_store


@dataclass
class WorkerResources:
    settings: Settings
    db: Database
    email: EmailBackend
    keyring: Keyring
    blob_store: BlobStore


_current: WorkerResources | None = None


def resources() -> WorkerResources:
    if _current is None:
        raise RuntimeError("worker resources are not open (tasks run inside run_worker / worker_resources)")
    return _current


@asynccontextmanager
async def worker_resources(
    settings: Settings, *, email: EmailBackend | None = None, db: Database | None = None
) -> AsyncIterator[WorkerResources]:
    global _current
    owns_db = db is None
    opened = WorkerResources(
        settings=settings,
        db=db or app_database(settings),
        email=email or backend_for(settings),
        keyring=Keyring.from_settings(settings),
        blob_store=open_blob_store(settings),
    )
    previous, _current = _current, opened
    try:
        yield opened
    finally:
        _current = previous
        if owns_db:
            await opened.db.dispose()

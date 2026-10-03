"""Per-process resources for task code: settings, the app-role database, the email backend, the
platform blob store, credits and billing, the job queue and the LLM runtime (router, providers, breakers).

Opened by `run_worker` for the lifetime of a worker (including the embedded worker of `docextract
all`). Task functions call `resources()`; tests open `worker_resources()` themselves. The LLM runtime
is built at startup, so an invalid llm.yaml — or, in cloud mode, uncertified models or no provider —
stops the worker immediately (§10.6, D-028).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from docextract.billing.credits import Credits, credits_for
from docextract.billing.service import BillingService, open_billing
from docextract.config import Settings
from docextract.db.engine import Database, app_database
from docextract.email.backends import EmailBackend, backend_for
from docextract.llm.breakers import PostgresBreakerStore
from docextract.llm.byo import OrgKeyring, base_url_allows_private
from docextract.llm.runtime import LLMRuntime, open_runtime
from docextract.plugins import load_plugins
from docextract.queue.jobqueue import JobQueue, ProcrastinateJobQueue
from docextract.security.envelope import Keyring
from docextract.storage import BlobStore, open_blob_store
from docextract.storage.byo import StoreResolver


@dataclass
class WorkerResources:
    settings: Settings
    db: Database
    email: EmailBackend
    keyring: Keyring
    blob_store: BlobStore
    credits: Credits
    billing: BillingService
    job_queue: JobQueue
    llm: LLMRuntime
    # Resolves a document's store: `blob_store` or the organization's own bucket (M10).
    stores: StoreResolver
    # Organizations' own LLM keys: the router each organization gets (M10).
    byo_llm: OrgKeyring


_current: WorkerResources | None = None


def resources() -> WorkerResources:
    if _current is None:
        raise RuntimeError("worker resources are not open (tasks run inside run_worker / worker_resources)")
    return _current


@asynccontextmanager
async def worker_resources(
    settings: Settings,
    *,
    email: EmailBackend | None = None,
    db: Database | None = None,
    blob_store: BlobStore | None = None,
    llm: LLMRuntime | None = None,
    job_queue: JobQueue | None = None,
    billing: BillingService | None = None,
) -> AsyncIterator[WorkerResources]:
    global _current
    owns_db = db is None
    database = db or app_database(settings)
    owns_llm = llm is None
    keyring = Keyring.from_settings(settings)
    platform_store = blob_store or open_blob_store(settings)
    runtime = llm or open_runtime(settings, store=PostgresBreakerStore(database))
    opened = WorkerResources(
        settings=settings,
        db=database,
        email=email or backend_for(settings),
        keyring=keyring,
        blob_store=platform_store,
        credits=credits_for(settings),
        billing=billing or open_billing(settings, load_plugins(settings)),
        job_queue=job_queue or ProcrastinateJobQueue(),
        llm=runtime,
        stores=StoreResolver(platform_store, keyring, settings),
        byo_llm=OrgKeyring(runtime, keyring, allow_private=base_url_allows_private(settings)),
    )
    previous, _current = _current, opened
    try:
        yield opened
    finally:
        _current = previous
        await opened.byo_llm.aclose()
        if owns_llm:
            await opened.llm.aclose()
        if billing is None:
            await opened.billing.aclose()
        if owns_db:
            await opened.db.dispose()

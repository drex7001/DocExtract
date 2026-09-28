"""The Procrastinate application (D-005, D-006).

Tasks are declared on the single module-level `procrastinate_app`. `open_queue(settings)` opens it on
a psycopg 3 pool built from the settings, so importing tasks needs no database. (Procrastinate's
`with_connector` copy is not used: periodic tasks keep deferring through the original app.)
Workers connect as the *app* role; request handlers enqueue through `JobQueue.defer_in_tx` on their
SQLAlchemy transaction instead.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import procrastinate
from psycopg_pool import AsyncConnectionPool

from docextract.config import Settings, psycopg_conninfo

QUEUE_EXTRACT = "extract"
QUEUE_WEBHOOKS = "webhooks"
QUEUE_MAINTENANCE = "maintenance"

WORKER_QUEUES = (QUEUE_EXTRACT, QUEUE_WEBHOOKS)
SCHEDULER_QUEUES = (QUEUE_MAINTENANCE,)

procrastinate_app = procrastinate.App(
    connector=procrastinate.PsycopgConnector(),
    import_paths=["docextract.queue.tasks"],
)


@asynccontextmanager
async def open_queue(settings: Settings, *, max_pool_size: int) -> AsyncIterator[procrastinate.App]:
    pool = AsyncConnectionPool(
        psycopg_conninfo(settings.database_url),
        min_size=1,
        max_size=max_pool_size,
        open=False,
        check=AsyncConnectionPool.check_connection,
        name="procrastinate",
    )
    await pool.open(wait=True, timeout=30)
    try:
        async with procrastinate_app.open_async(pool=pool):
            yield procrastinate_app
    finally:
        await pool.close()

"""Worker processes for the `worker`, `scheduler` and `all` roles (D-022).

Procrastinate's worker stops gracefully when cancelled or signalled: it stops fetching, waits up to
`shutdown_graceful_timeout_s` (120 s) for in-flight jobs, then exits (ARCHITECTURE.md §12.6).
"""

from __future__ import annotations

from collections.abc import Iterable

from procrastinate.app import WorkerOptions

from docextract.config import Settings
from docextract.observability.metrics import start_metrics_server
from docextract.observability.tracing import configure_tracing, shutdown_tracing
from docextract.queue.app import open_queue
from docextract.queue.resources import worker_resources


async def run_worker(
    settings: Settings,
    *,
    name: str,
    queues: Iterable[str] | None,
    concurrency: int,
    wait: bool = True,
    install_signal_handlers: bool = True,
) -> None:
    options: WorkerOptions = {
        "name": name,
        "concurrency": concurrency,
        "wait": wait,
        "install_signal_handlers": install_signal_handlers,
        "shutdown_graceful_timeout": settings.shutdown_graceful_timeout_s,
    }
    if queues is not None:  # omitted = every queue
        options["queues"] = list(queues)
    if not settings.embedded_worker:  # `all` starts these with the API
        configure_tracing(settings, role=name)
        start_metrics_server(settings.metrics_port, settings.metrics_host)
    try:
        async with worker_resources(settings), open_queue(settings, max_pool_size=concurrency + 2) as app:
            await app.run_worker_async(**options)
    finally:
        if not settings.embedded_worker:
            shutdown_tracing()

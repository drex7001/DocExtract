"""FastAPI application factory (`uvicorn docextract.app:create_app --factory`)."""

from __future__ import annotations

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI

from docextract import __version__
from docextract.api import docs, health, internal, v1
from docextract.api.limits import RateLimitHeadersMiddleware
from docextract.auth.oidc import OIDCClient
from docextract.billing import provider_routes as billing_routes
from docextract.billing.credits import credits_for
from docextract.billing.entitlements import EntitlementsCache
from docextract.billing.service import open_billing
from docextract.config import Settings, get_settings
from docextract.db.engine import app_database
from docextract.errors import install_error_handlers
from docextract.llm.config import llm_status
from docextract.logs import configure_logging, get_logger
from docextract.middleware import RequestContextMiddleware, SecurityHeadersMiddleware, content_security_policy
from docextract.observability.metrics import start_metrics_server
from docextract.observability.tracing import configure_tracing, shutdown_tracing
from docextract.plugins import load_plugins
from docextract.queue.jobqueue import ProcrastinateJobQueue
from docextract.ratelimit import rate_limiter_for
from docextract.responses import DecimalJSONResponse
from docextract.security.envelope import Keyring
from docextract.spa import SPAFallback
from docextract.storage import open_blob_store, storage_image_origins
from docextract.storage import routes as storage_routes
from docextract.storage.byo import StoreResolver

log = get_logger("docextract.app")


def _start_embedded_worker(settings: Settings) -> asyncio.Task[None]:
    from docextract.queue.runner import run_worker

    task = asyncio.create_task(
        run_worker(
            settings,
            name="all",
            queues=None,  # the `all` role serves every queue, including scheduler work
            concurrency=settings.worker_concurrency,
            install_signal_handlers=False,  # uvicorn owns signals; lifespan shutdown cancels us
        ),
        name="embedded-worker",
    )

    def _on_done(finished: asyncio.Task[None]) -> None:
        if finished.cancelled():
            return
        # The worker must never stop on its own; fail fast so the container restarts.
        log.critical("embedded_worker_stopped", error=repr(finished.exception()))
        os.kill(os.getpid(), signal.SIGTERM)

    task.add_done_callback(_on_done)
    return task


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings: Settings = app.state.settings
    app.state.db = app_database(settings)
    app.state.rate_limiter = rate_limiter_for(settings, app.state.db)
    configure_tracing(settings, role="all" if settings.embedded_worker else "api")
    start_metrics_server(settings.metrics_port, settings.metrics_host)
    worker = _start_embedded_worker(settings) if settings.embedded_worker else None
    log.info("startup", version=__version__, edition=app.state.plugins.edition, embedded_worker=worker is not None)
    for warning in app.state.plugins.startup_warnings():
        log.warning("edition_warning", message=warning)
    try:
        yield
    finally:
        if worker is not None:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        await app.state.rate_limiter.close()
        await app.state.billing.aclose()
        await app.state.db.dispose()
        if getattr(app.state, "admin_db", None) is not None:  # the operator console's, opened on first use
            await app.state.admin_db.dispose()
        shutdown_tracing()
        log.info("shutdown")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, settings.log_format)

    app = FastAPI(
        title="DocExtract API",
        version=__version__,
        docs_url=None,  # Scalar at /docs (api/docs.py), from the public spec only
        redoc_url=None,
        openapi_url=None,
        default_response_class=DecimalJSONResponse,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.plugins = load_plugins(settings)
    app.state.keyring = Keyring.from_settings(settings)
    app.state.job_queue = ProcrastinateJobQueue()
    app.state.oidc = OIDCClient()
    app.state.blob_store = open_blob_store(settings)
    app.state.stores = StoreResolver(app.state.blob_store, app.state.keyring, settings)
    app.state.credits = credits_for(settings)
    app.state.billing = open_billing(settings, app.state.plugins)
    app.state.entitlements_cache = EntitlementsCache()
    app.state.llm_status = llm_status(settings)

    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(storage_routes.router)
    app.include_router(docs.router)
    app.include_router(v1.router)
    app.include_router(internal.router)
    app.include_router(billing_routes.router)
    for router in app.state.plugins.routers:
        app.include_router(router)
    if app.state.plugins.internal_routers:
        plugin_internal = internal.plugin_router()
        for router in app.state.plugins.internal_routers:
            plugin_internal.include_router(router)
        app.include_router(plugin_internal)
    app.router.default = SPAFallback(settings.resolved_frontend_dist_dir)

    # Last added = outermost: security headers wrap the request-context middleware so even its
    # last-resort 500 response carries them.
    app.add_middleware(RateLimitHeadersMiddleware, prefix=v1.PUBLIC_PREFIX)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        SecurityHeadersMiddleware,
        hsts=settings.public_base_url.scheme == "https",
        csp=content_security_policy(storage_image_origins(settings)),
    )
    return app

"""`docextract` command line: one image, roles selected by command (ARCHITECTURE.md §2, §3.4)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import click
from pydantic import ValidationError

from docextract import __version__
from docextract.config import MissingSettingError, Settings, format_settings_error, get_settings

_PACKAGE_DIR = Path(__file__).resolve().parent


def _load_settings() -> Settings:
    try:
        return get_settings()
    except ValidationError as exc:
        click.echo(format_settings_error(exc), err=True)
        sys.exit(2)


def _serve(host: str, port: int, reload: bool, *, embedded_worker: bool) -> None:
    import uvicorn

    settings = _load_settings()
    if embedded_worker:
        # Read by Settings in this process and in uvicorn's reload subprocess alike.
        os.environ["DOCEXTRACT_EMBEDDED_WORKER"] = "true"
        get_settings.cache_clear()
    reload_dirs = [str(_PACKAGE_DIR)]
    ee_src = _PACKAGE_DIR.parents[2] / "ee" / "src"
    if ee_src.is_dir():
        reload_dirs.append(str(ee_src))
    uvicorn.run(
        "docextract.app:create_app",
        factory=True,
        host=host,
        port=port,
        reload=reload,
        reload_dirs=reload_dirs if reload else None,
        log_config=None,  # docextract.logs configures logging
        access_log=False,  # RequestContextMiddleware writes access lines
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        timeout_graceful_shutdown=int(settings.shutdown_graceful_timeout_s),
    )


def _run_worker_role(name: str, queues: tuple[str, ...] | None, concurrency: int) -> None:
    from docextract.logs import configure_logging
    from docextract.queue.runner import run_worker

    settings = _load_settings()
    configure_logging(settings.log_level, settings.log_format)
    asyncio.run(run_worker(settings, name=name, queues=queues, concurrency=concurrency))


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="docextract")
def main() -> None:
    """DocExtract: one image, roles selected by command."""


_host = click.option("--host", default="0.0.0.0", show_default=True, help="Interface to bind.")  # noqa: S104
_port = click.option("--port", default=8000, show_default=True, type=int, help="Port to bind.")
_reload = click.option("--reload", is_flag=True, help="Restart on code changes (development only).")


@main.command()
@_host
@_port
@_reload
def api(host: str, port: int, reload: bool) -> None:
    """Serve the HTTP API (public /v1, internal dashboard API, SPA)."""
    _serve(host, port, reload, embedded_worker=False)


@main.command()
@click.option("--concurrency", type=int, default=None, help="Parallel jobs (default: DOCEXTRACT_WORKER_CONCURRENCY).")
@click.option(
    "--queue", "queues", multiple=True, help="Queue to consume (repeatable; default: extract, webhooks, email)."
)
def worker(concurrency: int | None, queues: tuple[str, ...]) -> None:
    """Process extraction and webhook jobs."""
    from docextract.queue.app import WORKER_QUEUES

    settings = _load_settings()
    _run_worker_role("worker", queues or WORKER_QUEUES, concurrency or settings.worker_concurrency)


@main.command()
def scheduler() -> None:
    """Run periodic and cross-tenant maintenance jobs (one replica)."""
    from docextract.queue.app import SCHEDULER_QUEUES

    settings = _load_settings()
    try:
        settings.require_admin_database_url()
    except MissingSettingError as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)
    _run_worker_role("scheduler", SCHEDULER_QUEUES, 2)


@main.command("all")
@_host
@_port
@_reload
def all_roles(host: str, port: int, reload: bool) -> None:
    """API + worker + scheduler in one process (small self-host, development)."""
    _serve(host, port, reload, embedded_worker=True)


@main.command()
def migrate() -> None:
    """Apply database migrations (forward-only) as the admin role."""
    from docextract.db.migrate import MigrationError, upgrade_to_head
    from docextract.logs import configure_logging

    settings = _load_settings()
    configure_logging(settings.log_level, settings.log_format)
    try:
        asyncio.run(upgrade_to_head(settings))
    except (MissingSettingError, MigrationError) as exc:
        click.echo(str(exc), err=True)
        sys.exit(1)
    click.echo("Database is up to date.")


@main.command()
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
def doctor(as_json: bool) -> None:
    """Validate configuration and dependencies; exits non-zero if any check fails."""
    from docextract.doctor import Status, as_dicts, render_text, run_doctor
    from docextract.plugins import load_plugins

    try:
        settings = get_settings()
    except ValidationError as exc:
        if as_json:
            click.echo(
                json.dumps([{"name": "config", "status": "fail", "message": format_settings_error(exc), "hint": None}])
            )
        else:
            click.echo("  ✗ config  " + format_settings_error(exc).replace("\n", "\n    "), err=True)
        sys.exit(1)
    registry = load_plugins(settings)
    results = asyncio.run(run_doctor(settings, registry))
    if as_json:
        click.echo(json.dumps(as_dicts(results), indent=2))
    else:
        click.echo(f"DocExtract {__version__} — {registry.edition} edition, {settings.deployment_mode} mode")
        click.echo(render_text(results))
    sys.exit(1 if any(r.status is Status.FAIL for r in results) else 0)


@main.command("create-admin")
@click.option("--demo", is_flag=True, help="Also seed a demo organization, owner user and API key.")
def create_admin(demo: bool) -> None:
    """Create the first platform admin (implemented in M2)."""
    click.echo("create-admin is implemented in milestone M2 (identity & orgs).", err=True)
    sys.exit(2)


@main.command("eval")
@click.option("--route", default="extract", show_default=True)
@click.option("--model", default=None, help="provider:model to evaluate.")
def eval_(route: str, model: str | None) -> None:
    """Run the golden-set evaluation (implemented in M4)."""
    click.echo("eval is implemented in milestone M4 (pipeline & LLM router).", err=True)
    sys.exit(2)


if __name__ == "__main__":  # pragma: no cover
    main()

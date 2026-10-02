"""`docextract` command line: one image, roles selected by command (ARCHITECTURE.md §2, §3.4)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import click
from pydantic import SecretStr, ValidationError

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
        server_header=False,  # no "server: uvicorn" banner (§17)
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
@click.option(
    "--check",
    is_flag=True,
    help="Only check (with the app role) that the database is at the code's migrations; exit 1 when it isn't.",
)
def migrate(check: bool) -> None:
    """Apply database migrations (forward-only) and upsert built-in templates and plans, as the admin role."""
    from docextract.db.migrate import MigrationError, migrate_with_plans, pending_heads
    from docextract.logs import configure_logging

    settings = _load_settings()
    configure_logging(settings.log_level, settings.log_format)
    if check:
        try:
            pending = asyncio.run(pending_heads(settings))
        except Exception as exc:  # the database isn't reachable (yet)
            click.echo(f"Cannot check the migrations: {exc}", err=True)
            sys.exit(1)
        if pending:
            click.echo(f"Migrations pending: {', '.join(sorted(pending))}. Run `docextract migrate`.", err=True)
            sys.exit(1)
        click.echo("Database is up to date.")
        return
    try:
        report, plans = asyncio.run(migrate_with_plans(settings))
    except (MissingSettingError, MigrationError, ValueError) as exc:
        click.echo(str(exc), err=True)
        sys.exit(1)
    click.echo("Database is up to date.")
    for label, keys in (("added", report.created), ("new version", report.new_versions), ("archived", report.archived)):
        if keys:
            click.echo(f"Built-in templates {label}: {', '.join(keys)}")
    for label, keys in (("added", plans.created), ("updated", plans.updated), ("deactivated", plans.deactivated)):
        if keys:
            click.echo(f"Plans {label}: {', '.join(keys)}")


@main.command("bootstrap-db")
@click.option("--maintenance-db", default="postgres", show_default=True, help="Database the master user connects to.")
def bootstrap_db(maintenance_db: str) -> None:
    """Create the admin and app roles and the database as a managed PostgreSQL's master user (RDS, Cloud SQL, Azure).

    Roles, passwords and the database come from DOCEXTRACT_ADMIN_DATABASE_URL and DOCEXTRACT_DATABASE_URL; the master
    user from DOCEXTRACT_BOOTSTRAP_USER and DOCEXTRACT_BOOTSTRAP_PASSWORD (prompted when unset). Safe to run again:
    roles get the URLs' passwords, the database keeps its data. Then run `docextract migrate`.
    """
    from docextract.db.bootstrap import BootstrapError, bootstrap_database

    settings = _load_settings()
    password = settings.bootstrap_password.get_secret_value() if settings.bootstrap_password else None
    if password is None:
        if not sys.stdin.isatty():
            click.echo("Set DOCEXTRACT_BOOTSTRAP_PASSWORD (the master user's password).", err=True)
            sys.exit(2)
        password = click.prompt(f"Password of {settings.bootstrap_user}", hide_input=True)
    try:
        report = asyncio.run(
            bootstrap_database(
                settings,
                master_user=settings.bootstrap_user,
                master_password=password,
                maintenance_db=maintenance_db,
            )
        )
    except (MissingSettingError, BootstrapError) as exc:
        click.echo(str(exc), err=True)
        sys.exit(1)
    for item in report.created:
        click.echo(f"Created {item}")
    for item in report.updated:
        click.echo(f"Role {item} exists: password set from its URL")
    click.echo(f"Database {report.database} is ready. Next: docextract migrate")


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
@click.option("--email", help="Email of the platform admin to create.")
@click.option("--name", default="Admin", show_default=True, help="Display name.")
@click.option("--org-name", default=None, help="Also create an organization owned by the admin.")
@click.option("--password-stdin", is_flag=True, help="Read the password from stdin instead of prompting.")
@click.option("--demo", is_flag=True, help="Seed a demo organization, owner@example.com / password and an API key.")
@click.option("--insecure-demo", is_flag=True, help="Allow --demo on a non-localhost DOCEXTRACT_PUBLIC_BASE_URL.")
def create_admin(
    email: str | None, name: str, org_name: str | None, password_stdin: bool, demo: bool, insecure_demo: bool
) -> None:
    """Create a platform admin (verified), or seed the local demo with --demo."""
    from docextract.auth.bootstrap import BootstrapError, create_admin, demo_refusal, seed_demo
    from docextract.auth.passwords import check_password_policy
    from docextract.db.engine import app_database
    from docextract.errors import APIError
    from docextract.logs import configure_logging

    settings = _load_settings()
    configure_logging("WARNING", settings.log_format)
    if demo:
        refusal = demo_refusal(settings, insecure_demo=insecure_demo)
        if refusal:
            click.echo(refusal, err=True)
            sys.exit(2)
    elif not email:
        click.echo("Pass --email (or --demo for local demo data).", err=True)
        sys.exit(2)

    password = ""
    if not demo:
        password = (
            sys.stdin.readline().rstrip("\n")
            if password_stdin
            else click.prompt("Password", hide_input=True, confirmation_prompt=True)
        )
        try:
            check_password_policy(password)
        except APIError as exc:
            click.echo(exc.message, err=True)
            sys.exit(2)

    async def run() -> None:
        db = app_database(settings)
        try:
            if demo:
                seed = await seed_demo(db)
                assert seed.admin.organization is not None
                org = seed.admin.organization
                click.echo(f"Demo organization: {org.name}  ({settings.public_origin}/o/{org.slug})")
                click.echo("Owner (also platform admin): owner@example.com / password")
                click.echo(f"Live API key (shown once, store it now): {seed.api_key}")
            else:
                assert email is not None
                admin = await create_admin(db, email=email, name=name, password=password, org_name=org_name)
                click.echo(f"Platform admin created: {admin.email}")
                if admin.organization is not None:
                    click.echo(f"Organization: {admin.organization.name}  (/o/{admin.organization.slug})")
        finally:
            await db.dispose()

    try:
        asyncio.run(run())
    except BootstrapError as exc:
        click.echo(f"{exc}.", err=True)
        sys.exit(1)
    except APIError as exc:
        click.echo(exc.message, err=True)
        sys.exit(2)


@main.command("rotate-keys")
@click.option("--dry-run", is_flag=True, help="Only report how many stored secrets use which key.")
def rotate_keys(dry_run: bool) -> None:
    """Re-wrap stored secrets under the current key: DOCEXTRACT_KMS_KEY_ARN, else DOCEXTRACT_ENCRYPTION_MASTER_KEY.

    Master key rotation: put the old key in DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS, set a new master key, restart, run
    this command, then remove the old key. Moving to AWS KMS: set DOCEXTRACT_KMS_KEY_ARN (keep the master key so old
    values can be read), restart, run this command, then drop the master key. Another KMS key: the old ARN goes in
    DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS.
    """
    from docextract.db.engine import admin_database
    from docextract.security.envelope import Keyring
    from docextract.security.rotation import rewrap_all

    settings = _load_settings()
    try:
        settings.require_admin_database_url()
    except MissingSettingError as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)

    async def run() -> int:
        db = admin_database(settings, use_pool=False)
        try:
            keyring = Keyring.from_settings(settings)
            status = await rewrap_all(db.engine, keyring, dry_run=dry_run)
        finally:
            await db.dispose()
        for column, counts in status.by_column.items():
            current, previous, unknown = counts["current"], counts["previous"], counts["unknown"]
            click.echo(f"{column}: {current} current, {previous} previous key, {unknown} unknown key")
        if status.unknown:
            click.echo(
                f"{status.unknown} value(s) use a key this instance doesn't have; add it to "
                "DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS (a KMS key: DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS) and run again.",
                err=True,
            )
            return 1
        target = "the KMS key" if keyring.uses_kms else "the current master key"
        click.echo("Dry run: nothing changed." if dry_run else f"All stored secrets use {target}.")
        return 0

    sys.exit(asyncio.run(run()))


def default_cases_dir(model: str | None) -> Path:
    """Local golden set first (real documents, never committed), then the committed benchmark; the Fake
    provider only has canned answers for the seed fixtures."""
    from docextract.config import SEED_FIXTURES_DIR

    if model is not None and model.startswith("fake:"):
        return SEED_FIXTURES_DIR
    for candidate in (SEED_FIXTURES_DIR.parent / "golden", SEED_FIXTURES_DIR.parent / "benchmark"):
        if candidate.is_dir() and any(candidate.glob("*/document.*")):
            return candidate
    return SEED_FIXTURES_DIR


@main.command("eval")
@click.option(
    "--cases",
    "cases_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=None,
    help="Directory of cases (default: your local eval/golden when it has cases, else the committed eval/benchmark; "
    "eval/seed for --model fake:…).",
)
@click.option(
    "--route",
    type=click.Choice(["classify", "extract", "escalate"]),
    default="extract",
    show_default=True,
    help="Route that --model replaces.",
)
@click.option(
    "--model", default=None, help="provider:model from llm.yaml to evaluate, e.g. openai:gpt-6-luna or fake:seed."
)
@click.option("--no-escalation", is_flag=True, help="Measure the first answer only.")
@click.option("--limit", type=int, default=None, help="Only the first N cases.")
@click.option("--json", "as_json", is_flag=True, help="Machine-readable output.")
@click.option(
    "--fail-under", type=float, default=None, help="Exit 1 when field accuracy (0-1) is below this (CI gate)."
)
def eval_(
    cases_dir: Path | None,
    route: str,
    model: str | None,
    no_escalation: bool,
    limit: int | None,
    as_json: bool,
    fail_under: float | None,
) -> None:
    """Run the pipeline on evaluation cases and print field accuracy, line-item recall/precision,
    validation pass rate, auto-completion rate, cost per 1k pages and latency (ARCHITECTURE.md §16).
    Calls real providers (and costs money) unless --model fake:…; no database is needed."""
    from docextract.evaluation import render, run_eval
    from docextract.llm.config import LLMConfigError
    from docextract.logs import configure_logging

    try:
        settings = get_settings()
    except ValidationError:
        # The evaluation touches no database and signs nothing: placeholders for those settings only
        # (anything else invalid in the environment still fails below).
        try:
            settings = Settings(
                database_url="postgresql://eval@localhost/unused",
                secret_key=SecretStr("eval-only-" + "x" * 32),
                encryption_master_key=SecretStr("eval-only-" + "y" * 32),
            )
        except ValidationError as exc:
            click.echo(format_settings_error(exc), err=True)
            sys.exit(2)
    configure_logging("WARNING", settings.log_format)
    if cases_dir is None:
        cases_dir = default_cases_dir(model)
    try:
        report = asyncio.run(
            run_eval(
                settings,
                cases_dir,
                purpose=route,  # type: ignore[arg-type]
                model=model,
                escalation=not no_escalation,
                limit=limit,
            )
        )
    except (LLMConfigError, FileNotFoundError, ValueError) as exc:
        click.echo(str(exc), err=True)
        sys.exit(2)
    if as_json:
        from docextract import jsonutil

        click.echo(jsonutil.dumps_str(report.as_json()))
    else:
        click.echo(f"Cases: {cases_dir}")
        click.echo(render(report))
    accuracy = report.summary()["field_accuracy"]
    if fail_under is not None and (accuracy is None or float(accuracy) < fail_under):
        click.echo(f"Field accuracy {accuracy} is below {fail_under}.", err=True)
        sys.exit(1)


if __name__ == "__main__":  # pragma: no cover
    main()

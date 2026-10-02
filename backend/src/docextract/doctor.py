"""`docextract doctor`: validate configuration and dependencies, fail fast with actionable messages
(ARCHITECTURE.md §5 — the most important command for self-hosters).

Checks are async callables returning a `CheckResult`; plugins add their own via
`PluginRegistry.add_doctor_check`.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import subprocess
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from enum import StrEnum

from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from docextract.config import Settings, redact_url
from docextract.db.engine import Database
from docextract.db.migrate import alembic_config, current_revisions, unknown_revisions
from docextract.email.backends import SMTPBackend
from docextract.plugins import PluginRegistry
from docextract.security.envelope import DecryptionError, Keyring
from docextract.security.kms import KmsError
from docextract.security.rotation import key_status

MIN_POSTGRES_VERSION = 160000


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skip"


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: Status
    message: str
    hint: str | None = None


@dataclass
class DoctorContext:
    settings: Settings
    registry: PluginRegistry
    app_engine: AsyncEngine | None = None
    admin_engine: AsyncEngine | None = None
    results: dict[str, CheckResult] = field(default_factory=dict)

    def passed(self, name: str) -> bool:
        result = self.results.get(name)
        return result is not None and result.status in (Status.OK, Status.WARN)


Check = Callable[[DoctorContext], Awaitable[CheckResult]]


def _skip(name: str, because: str) -> CheckResult:
    return CheckResult(name, Status.SKIP, f"skipped: {because}")


async def check_secrets(ctx: DoctorContext) -> CheckResult:
    name = "secrets"
    settings = ctx.settings
    if settings.uses_dev_insecure_secrets and not settings.is_localhost:
        return CheckResult(
            name,
            Status.FAIL,
            "development secrets are in use on a non-localhost deployment",
            "Set DOCEXTRACT_SECRET_KEY and DOCEXTRACT_ENCRYPTION_MASTER_KEY to fresh values (openssl rand -hex 32).",
        )
    if settings.uses_dev_insecure_secrets:
        return CheckResult(name, Status.WARN, "development secrets in use (fine for local development only)")
    return CheckResult(name, Status.OK, "secret key and encryption master key set")


async def _probe_database(name: str, engine: AsyncEngine | None, url_setting: str, url: str | None) -> CheckResult:
    if engine is None or url is None:
        return CheckResult(
            name, Status.FAIL, f"{url_setting} is not set", f"Set {url_setting} (see deploy/.env.example)."
        )
    try:
        async with asyncio.timeout(10):
            async with engine.connect() as connection:
                row = (
                    await connection.execute(text("SELECT current_setting('server_version_num')::int, current_user"))
                ).one()
    except Exception as exc:
        return CheckResult(
            name,
            Status.FAIL,
            f"cannot connect to {redact_url(url)}: {exc}",
            f"Check {url_setting}, that PostgreSQL is running and reachable, and the role's password.",
        )
    version_num, user = int(row[0]), str(row[1])
    if version_num < MIN_POSTGRES_VERSION:
        return CheckResult(
            name, Status.FAIL, f"PostgreSQL {version_num} is too old", "PostgreSQL 16 or newer is required."
        )
    return CheckResult(
        name, Status.OK, f"connected as {user} (PostgreSQL {version_num // 10000}.{version_num % 10000})"
    )


async def check_database_app(ctx: DoctorContext) -> CheckResult:
    return await _probe_database("database.app", ctx.app_engine, "DOCEXTRACT_DATABASE_URL", ctx.settings.database_url)


async def check_database_admin(ctx: DoctorContext) -> CheckResult:
    return await _probe_database(
        "database.admin", ctx.admin_engine, "DOCEXTRACT_ADMIN_DATABASE_URL", ctx.settings.admin_database_url
    )


async def check_migrations(ctx: DoctorContext) -> CheckResult:
    name = "migrations"
    if not ctx.passed("database.admin") or ctx.admin_engine is None:
        return _skip(name, "admin database connection failed")
    config = alembic_config(ctx.settings, ctx.registry)
    heads = frozenset(ScriptDirectory.from_config(config).get_heads())
    async with ctx.admin_engine.connect() as connection:
        current = await connection.run_sync(current_revisions)
        unknown = await connection.run_sync(unknown_revisions, config)
    expected = ", ".join(sorted(heads))
    known = current - set(unknown)
    if known == heads:
        note = f"; kept from a plugin that isn't installed: {', '.join(unknown)}" if unknown else ""
        return CheckResult(name, Status.OK, f"database at head ({expected}){note}")
    return CheckResult(
        name,
        Status.FAIL,
        f"database at {', '.join(sorted(known)) or 'no revision'}, code expects {expected}",
        "Run `docextract migrate`.",
    )


async def check_app_role(ctx: DoctorContext) -> CheckResult:
    name = "rls.app_role"
    if not ctx.passed("database.app") or ctx.app_engine is None:
        return _skip(name, "app database connection failed")
    async with ctx.app_engine.connect() as connection:
        row = (
            await connection.execute(
                # Owning a table, or being a member of a role that owns one (the admin role), would exempt the app role
                # from RLS or hand it the admin's `admin_access` policies (D-043).
                text(
                    "SELECT r.rolsuper, r.rolbypassrls,"
                    " (SELECT count(*) FROM pg_tables t WHERE t.schemaname = 'public'"
                    "  AND pg_has_role(current_user, t.tableowner, 'MEMBER'))"
                    " FROM pg_roles r WHERE r.rolname = current_user"
                )
            )
        ).one()
    problems = []
    if row[0]:
        problems.append("is a superuser")
    if row[1]:
        problems.append("has BYPASSRLS")
    if row[2]:
        problems.append(f"owns {row[2]} table(s) or is a member of their owner")
    if problems:
        return CheckResult(
            name,
            Status.FAIL,
            f"the app role {', '.join(problems)}, so Row-Level Security would not apply",
            "DOCEXTRACT_DATABASE_URL must use a separate, non-owner role without BYPASSRLS "
            "(docextract_app; see deploy/postgres/init/01-roles.sh).",
        )
    return CheckResult(name, Status.OK, "app role cannot bypass Row-Level Security")


# Tenant tables (an `organization_id` column) and user-owned tables (a `user_id` column), plus the
# two anchor tables themselves, must have RLS enabled and forced.
TENANT_TABLES_WITHOUT_RLS_SQL = """
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r'
  AND (c.relname IN ('organizations', 'users')
       OR EXISTS (SELECT 1 FROM pg_attribute a
                  WHERE a.attrelid = c.oid AND a.attname IN ('organization_id', 'user_id') AND NOT a.attisdropped))
  AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
ORDER BY c.relname
"""


# RLS tables the admin role can't see past: it has no BYPASSRLS and no `admin_access` policy names it (D-043).
ADMIN_BLOCKED_TABLES_SQL = """
SELECT c.relname
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND c.relrowsecurity
  AND NOT EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = current_user AND (r.rolsuper OR r.rolbypassrls))
  AND NOT EXISTS (
    SELECT 1 FROM pg_policy p
    WHERE p.polrelid = c.oid AND p.polname = 'admin_access'
      AND (SELECT oid FROM pg_roles WHERE rolname = current_user) = ANY (p.polroles))
ORDER BY c.relname
"""


async def check_admin_role(ctx: DoctorContext) -> CheckResult:
    name = "rls.admin_role"
    if not ctx.passed("migrations") or ctx.admin_engine is None:
        return _skip(name, "migrations are not current")
    async with ctx.admin_engine.connect() as connection:
        bypass: bool = (
            await connection.execute(text("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user"))
        ).scalar_one()
        blocked: list[str] = list((await connection.execute(text(ADMIN_BLOCKED_TABLES_SQL))).scalars())
    if blocked:
        return CheckResult(
            name,
            Status.FAIL,
            f"the admin role can't read past Row-Level Security on: {', '.join(blocked)}",
            "Run `docextract migrate` as the admin role (DOCEXTRACT_ADMIN_DATABASE_URL); it adds the "
            "admin_access policies.",
        )
    how = "BYPASSRLS" if bypass else "its admin_access policies"
    return CheckResult(name, Status.OK, f"the admin role reads across organizations through {how}")


async def check_tenant_tables(ctx: DoctorContext) -> CheckResult:
    name = "rls.tenant_tables"
    if not ctx.passed("database.admin") or ctx.admin_engine is None:
        return _skip(name, "admin database connection failed")
    async with ctx.admin_engine.connect() as connection:
        missing: list[str] = list((await connection.execute(text(TENANT_TABLES_WITHOUT_RLS_SQL))).scalars())
    if missing:
        return CheckResult(
            name, Status.FAIL, f"tenant tables without enforced RLS: {', '.join(missing)}", "Run `docextract migrate`."
        )
    return CheckResult(name, Status.OK, "every tenant table has Row-Level Security enabled and forced")


async def check_queue_schema(ctx: DoctorContext) -> CheckResult:
    name = "queue"
    if not ctx.passed("database.app") or ctx.app_engine is None:
        return _skip(name, "app database connection failed")
    async with ctx.app_engine.connect() as connection:
        present = (
            await connection.execute(text("SELECT to_regclass('public.procrastinate_jobs') IS NOT NULL"))
        ).scalar()
    if not present:
        return CheckResult(name, Status.FAIL, "job queue tables are missing", "Run `docextract migrate`.")
    return CheckResult(name, Status.OK, "job queue schema present")


_TESSERACT_VERSION = re.compile(r"tesseract\s+v?(\d+)\.(\d+)")


def _run(args: list[str]) -> str:
    completed = subprocess.run(args, capture_output=True, text=True, timeout=15, check=True)  # noqa: S603
    return completed.stdout + completed.stderr


async def check_tesseract(ctx: DoctorContext) -> CheckResult:
    name = "tesseract"
    hint = "Install Tesseract with orientation data (Debian/Ubuntu: apt install tesseract-ocr tesseract-ocr-osd)."
    binary = shutil.which("tesseract")
    if binary is None:
        return CheckResult(name, Status.FAIL, "tesseract binary not found on PATH", hint)
    try:
        version_output = await asyncio.to_thread(_run, [binary, "--version"])
        langs_output = await asyncio.to_thread(_run, [binary, "--list-langs"])
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(name, Status.FAIL, f"tesseract failed to run: {exc}", hint)
    match = _TESSERACT_VERSION.search(version_output)
    if match is None or int(match.group(1)) < 4:
        return CheckResult(name, Status.FAIL, "Tesseract 4 or newer is required", hint)
    if "osd" not in langs_output.split():
        return CheckResult(name, Status.FAIL, "Tesseract orientation data (osd) is missing", hint)
    return CheckResult(name, Status.OK, f"Tesseract {match.group(1)}.{match.group(2)} with orientation data")


async def check_encryption(ctx: DoctorContext) -> CheckResult:
    name = "encryption"
    if not ctx.passed("migrations") or ctx.admin_engine is None:
        return _skip(name, "database not migrated")
    keyring = Keyring.from_settings(ctx.settings)
    current = "the KMS key" if keyring.uses_kms else "the current master key"
    if keyring.uses_kms:
        try:
            await asyncio.to_thread(keyring.probe_kms)
        except (KmsError, DecryptionError) as exc:
            return CheckResult(
                name,
                Status.FAIL,
                f"KMS key {ctx.settings.kms_key_arn} can't be used: {exc}",
                "Allow kms:GenerateDataKey, kms:Decrypt, kms:Encrypt and kms:ReEncrypt* on the key to this role "
                "and check the key is enabled.",
            )
    status = await key_status(ctx.admin_engine, keyring)
    if status.unknown:
        return CheckResult(
            name,
            Status.FAIL,
            f"{status.unknown} stored secret(s) were encrypted with a key this instance doesn't have",
            "Add the old master key to DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS (or the old KMS key's ARN to "
            "DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS).",
        )
    if status.previous:
        return CheckResult(
            name,
            Status.WARN,
            f"{status.previous} stored secret(s) are not yet under {current}",
            "Run `docextract rotate-keys`, then remove the previous key from the configuration.",
        )
    return CheckResult(name, Status.OK, f"{status.current} stored secret(s), all under {current}")


async def check_email(ctx: DoctorContext) -> CheckResult:
    name = "email"
    settings = ctx.settings
    if settings.email_backend == "console":
        return CheckResult(
            name,
            Status.WARN,
            "EMAIL_BACKEND=console: verification, reset and invitation emails are only written to the log",
            "Set DOCEXTRACT_EMAIL_BACKEND=smtp and DOCEXTRACT_SMTP_* to deliver email.",
        )
    backend = SMTPBackend(settings, timeout_s=10)
    try:
        client = await asyncio.to_thread(backend.connect)
        await asyncio.to_thread(client.quit)
    except Exception as exc:
        return CheckResult(
            name,
            Status.FAIL,
            f"cannot reach SMTP server {settings.smtp_host}:{settings.smtp_port}: {exc}",
            "Check DOCEXTRACT_SMTP_HOST / PORT / SECURITY / USERNAME / PASSWORD.",
        )
    return CheckResult(
        name, Status.OK, f"SMTP server {settings.smtp_host}:{settings.smtp_port} accepted the connection"
    )


async def check_storage(ctx: DoctorContext) -> CheckResult:
    """Write, read back and delete a probe object (ARCHITECTURE.md §5)."""
    from docextract.storage import open_blob_store
    from docextract.storage.base import StorageError

    name = "storage"
    try:
        store = open_blob_store(ctx.settings)
    except Exception as exc:
        return CheckResult(
            name,
            Status.FAIL,
            f"cannot configure storage: {exc}",
            "Check DOCEXTRACT_STORAGE_URL and DOCEXTRACT_STORAGE_OPTIONS_JSON (docs-site/storage.md).",
        )
    try:
        async with asyncio.timeout(30):
            await store.healthcheck()
    except (StorageError, TimeoutError) as exc:
        return CheckResult(
            name,
            Status.FAIL,
            f"{store.description}: write/read/delete probe failed: {exc or 'timed out'}",
            "Check that the bucket or directory exists and the credentials allow put, get, list and delete "
            "(file:// needs a directory writable by UID 10001).",
        )
    return CheckResult(name, Status.OK, f"{store.description} is writable (probe written, read back, deleted)")


LLM_PING_TIMEOUT_S = 30


async def check_llm(ctx: DoctorContext) -> CheckResult:
    """llm.yaml / pricing.yaml resolve for this deployment, and each configured (provider, model) answers
    a minimal call (ARCHITECTURE.md §5)."""
    from docextract.llm.config import FAKE, LLMConfigError, load_llm_config
    from docextract.llm.runtime import build_runtime

    name = "llm"
    hint = "See docs-site/llm.md (provider keys: DOCEXTRACT_OPENAI_API_KEY, _ANTHROPIC_, _GEMINI_; llm.yaml)."
    try:
        config = load_llm_config(ctx.settings)
    except LLMConfigError as exc:
        return CheckResult(name, Status.FAIL, f"LLM configuration: {exc}", hint)
    if config.auto_fake:
        return CheckResult(
            name,
            Status.WARN,
            "no LLM provider is configured: documents are processed by the Fake provider and come back empty",
            "Set a provider key such as DOCEXTRACT_OPENAI_API_KEY, or point llm.yaml at a local model. " + hint,
        )
    runtime = build_runtime(config)
    failures: list[str] = []
    reachable: list[str] = []
    try:
        for entry in config.entries():
            if entry.provider == FAKE:
                continue
            try:
                async with asyncio.timeout(LLM_PING_TIMEOUT_S):
                    await runtime.providers[entry.provider].ping(entry.model)
            except Exception as exc:
                error = getattr(exc, "message", None) or str(exc) or type(exc).__name__
                failures.append(f"{entry.label}: {error[:200]}")
            else:
                reachable.append(entry.label)
    finally:
        await runtime.aclose()
    if failures:
        return CheckResult(
            name,
            Status.FAIL,
            f"{len(failures)} model(s) failed a test call: {'; '.join(failures)}",
            "Check the API key, the model id (retired models answer 404) and network access. " + hint,
        )
    skipped = [note for note in config.notes if "skipped" in note]
    message = f"{len(reachable)} model(s) answered: {', '.join(reachable)}"
    if skipped:
        message += f" ({len(skipped)} route entries skipped: no key)"
    return CheckResult(name, Status.OK, message)


async def check_billing(ctx: DoctorContext) -> CheckResult:
    """Plans are synced, every self-serve plan has prices with the provider, and the provider answers (§14)."""
    from docextract.billing.models import Plan
    from docextract.billing.plans import PlanConfigError, load_plans
    from docextract.billing.service import open_billing

    name = "billing"
    settings = ctx.settings
    try:
        plans = load_plans(settings.plans_file)
    except PlanConfigError as exc:
        return CheckResult(name, Status.FAIL, str(exc), "Fix the plans file (DOCEXTRACT_PLANS_FILE).")
    if not settings.billing_enabled:
        return CheckResult(name, Status.OK, "billing off: nothing is limited (DOCEXTRACT_BILLING_PROVIDER=none)")
    if not ctx.passed("migrations") or ctx.app_engine is None:
        return _skip(name, "database not migrated")
    async with ctx.app_engine.connect() as connection:
        rows = (await connection.execute(text("SELECT * FROM plans WHERE active"))).mappings().all()
    stored = {row["key"]: row for row in rows}
    missing = sorted(set(plans.plans) - set(stored))
    if missing:
        return CheckResult(
            name, Status.FAIL, f"plans not in the database: {', '.join(missing)}", "Run `docextract migrate`."
        )
    billing = open_billing(settings, ctx.registry)
    provider = billing.require()
    try:
        unpriced = [
            row["key"] for row in rows if row["self_serve"] and provider.price_id(Plan(**dict(row)), "month") is None
        ]
        if unpriced:
            return CheckResult(
                name,
                Status.FAIL,
                f"self-serve plans without a monthly price: {', '.join(sorted(unpriced))}",
                "Set the DOCEXTRACT_PADDLE_PRICE_* variables where `docextract migrate` runs, then migrate again.",
            )
        await provider.ping()
    finally:
        await billing.aclose()
    if provider.name == "fake":
        return CheckResult(name, Status.WARN, "fake billing provider: purchases are pretend (development only)")
    return CheckResult(name, Status.OK, f"{provider.name} billing configured, {len(rows)} active plans")


BUILTIN_CHECKS: list[Check] = [
    check_secrets,
    check_database_app,
    check_database_admin,
    check_migrations,
    check_app_role,
    check_tenant_tables,
    check_admin_role,
    check_queue_schema,
    check_storage,
    check_encryption,
    check_email,
    check_tesseract,
    check_llm,
    check_billing,
]


async def run_doctor(settings: Settings, registry: PluginRegistry) -> list[CheckResult]:
    ca_pem = settings.database_ca_cert_pem
    app_db = Database(settings.database_url, use_pool=False, ca_pem=ca_pem)
    admin_db = (
        Database(settings.admin_database_url, use_pool=False, ca_pem=ca_pem) if settings.admin_database_url else None
    )
    ctx = DoctorContext(settings, registry, app_db.engine, admin_db.engine if admin_db else None)
    try:
        for check in [*BUILTIN_CHECKS, *registry.doctor_checks]:
            try:
                result = await check(ctx)
            except Exception as exc:  # a crashing check is a failed check, never a crashed doctor
                result = CheckResult(getattr(check, "__name__", "check"), Status.FAIL, f"check crashed: {exc!r}")
            ctx.results[result.name] = result
    finally:
        await app_db.dispose()
        if admin_db is not None:
            await admin_db.dispose()
    return list(ctx.results.values())


_MARKS = {Status.OK: "✓", Status.WARN: "!", Status.FAIL: "✗", Status.SKIP: "-"}


def render_text(results: list[CheckResult]) -> str:
    width = max((len(r.name) for r in results), default=0)
    lines = []
    for result in results:
        lines.append(f"  {_MARKS[result.status]} {result.name.ljust(width)}  {result.message}")
        if result.hint and result.status in (Status.FAIL, Status.WARN):
            lines.append(f"    {' ' * width}  → {result.hint}")
    failed = sum(r.status is Status.FAIL for r in results)
    warned = sum(r.status is Status.WARN for r in results)
    lines.append("")
    lines.append(f"{failed} failed, {warned} warning(s)" if failed or warned else "All checks passed.")
    return "\n".join(lines)


def as_dicts(results: list[CheckResult]) -> list[dict[str, str | None]]:
    return [{**asdict(result), "status": result.status.value} for result in results]

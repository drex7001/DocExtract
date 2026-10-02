"""Programmatic Alembic (`docextract migrate`, doctor, tests). Always runs as the admin role.

`migrate` = schema upgrade + upsert of the built-in templates (`templates/builtin/*.json`, §11) and of the
plans (`billing/plans.yaml`, §14.2).

Migrations are forward-only. The app role's name comes from DOCEXTRACT_DATABASE_URL and is passed
to revisions (grants, default privileges) through `config.attributes["app_role"]`.

Plugins add their own branch (`PluginRegistry.add_migrations`, D-018): `ee/` keeps its tables in revisions `ee_NNNN`,
an independent branch with its own label, so the schema has one head per branch. `migrate` upgrades core to its head
first and then every plugin branch, so plugin revisions always run against the latest core schema. A database migrated
with a plugin that is no longer installed (an `EDITION=community` image after the full one) keeps that plugin's tables;
its revision rows are set aside while core upgrades and put back afterwards.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, text

from docextract.config import Settings
from docextract.db.engine import admin_database

if TYPE_CHECKING:
    from docextract.billing.plans import PlanSyncReport
    from docextract.plugins import PluginRegistry
    from docextract.templates.builtins import SyncReport


class MigrationError(RuntimeError):
    pass


def alembic_config(settings: Settings, registry: PluginRegistry | None = None) -> Config:
    if registry is None:
        from docextract.plugins import load_plugins

        registry = load_plugins(settings, publish_edition=False)
    config = Config()
    config.set_main_option("script_location", str(settings.migrations_dir))
    locations = [settings.migrations_dir / "versions", *registry.migration_locations]
    config.set_main_option("path_separator", "os")
    config.set_main_option("version_locations", os.pathsep.join(str(path) for path in locations))
    config.attributes["app_role"] = settings.app_role
    return config


def _labels(script: ScriptDirectory, revision: str) -> set[str]:
    found = script.get_revision(revision)
    return set(found.branch_labels) if found is not None else set()


def head_revisions(settings: Settings) -> frozenset[str]:
    """One head per branch: core's, and each installed plugin's."""
    return frozenset(ScriptDirectory.from_config(alembic_config(settings)).get_heads())


def head_revision(settings: Settings) -> str | None:
    """Core's head (the branch without a plugin label)."""
    script = ScriptDirectory.from_config(alembic_config(settings))
    core = [head for head in script.get_heads() if not _labels(script, head)]
    return core[0] if len(core) == 1 else None


def current_revisions(connection: Connection) -> frozenset[str]:
    return frozenset(MigrationContext.configure(connection).get_current_heads())


def current_revision(connection: Connection) -> str | None:
    """The database's core revision (plugin branches are named `<plugin>_NNNN`)."""
    core = sorted(rev for rev in current_revisions(connection) if rev[:1].isdigit())
    return core[-1] if core else None


def unknown_revisions(connection: Connection, config: Config) -> list[str]:
    """Revisions recorded in the database that no installed branch knows (a plugin that was removed)."""
    if not connection.dialect.has_table(connection, "alembic_version"):
        return []
    script = ScriptDirectory.from_config(config)
    recorded: list[str] = list(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())
    unknown = []
    for revision in recorded:
        try:
            script.get_revision(revision)
        except Exception:  # alembic raises ResolutionError / CommandError for unknown ids
            unknown.append(revision)
    return unknown


def _check_app_role_exists(connection: Connection, app_role: str) -> None:
    exists = connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": app_role}).scalar()
    if not exists:
        raise MigrationError(
            f"database role {app_role!r} (from DOCEXTRACT_DATABASE_URL) does not exist; create it first "
            "(see deploy/postgres/init/01-roles.sh)"
        )


# Serializes concurrent `docextract migrate` runs (several pods' init containers start at once on Kubernetes): the
# first upgrades, the others wait, then find nothing to do.
MIGRATION_LOCK_KEY = 0x646F6378  # "docx"


def _run(connection: Connection, config: Config, action: str) -> None:
    config.attributes["connection"] = connection
    if action == "upgrade":
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY})
        _check_app_role_exists(connection, config.attributes["app_role"])
        set_aside = unknown_revisions(connection, config)
        for revision in set_aside:  # restored below, in the same transaction
            connection.execute(text("DELETE FROM alembic_version WHERE version_num = :v"), {"v": revision})
        script = ScriptDirectory.from_config(config)
        core = [head for head in script.get_heads() if not _labels(script, head)]
        command.upgrade(config, core[0])
        command.upgrade(config, "heads")
        for revision in set_aside:
            connection.execute(text("INSERT INTO alembic_version (version_num) VALUES (:v)"), {"v": revision})
    elif action == "check":
        command.check(config)
    else:  # pragma: no cover - programming error
        raise ValueError(action)


async def upgrade_to_head(settings: Settings) -> None:
    db = admin_database(settings, use_pool=False)
    try:
        async with db.engine.begin() as connection:
            await connection.run_sync(_run, alembic_config(settings), "upgrade")
    finally:
        await db.dispose()


async def pending_heads(settings: Settings) -> frozenset[str]:
    """Heads the database hasn't reached yet, read with the app role (pods wait on this before starting)."""
    from docextract.db.engine import Database

    config = alembic_config(settings)
    heads = frozenset(ScriptDirectory.from_config(config).get_heads())
    db = Database(settings.database_url, use_pool=False, ca_pem=settings.database_ca_cert_pem)
    try:
        async with db.engine.connect() as connection:
            current = await connection.run_sync(current_revisions)
    finally:
        await db.dispose()
    return heads - current


async def check_models_match_schema(settings: Settings) -> None:
    """Raises `alembic.util.exc.AutogenerateDiffsDetected` if models and the database drift apart."""
    db = admin_database(settings, use_pool=False)
    try:
        async with db.engine.connect() as connection:
            await connection.run_sync(_run, alembic_config(settings), "check")
    finally:
        await db.dispose()


async def migrate(settings: Settings) -> SyncReport:
    """What `docextract migrate` does: upgrade the schema, then upsert the built-in templates and the plans."""
    report, _ = await migrate_with_plans(settings)
    return report


async def migrate_with_plans(settings: Settings) -> tuple[SyncReport, PlanSyncReport]:
    from docextract.billing.plans import load_plans, sync_plans
    from docextract.templates.builtins import sync_builtin_templates

    plans = load_plans(settings.plans_file)  # a broken plans file stops before the schema changes
    await upgrade_to_head(settings)
    db = admin_database(settings, use_pool=False)
    try:
        return await sync_builtin_templates(db, settings.templates_dir), await sync_plans(db, plans)
    finally:
        await db.dispose()

"""`docextract bootstrap-db` as a managed PostgreSQL's master user (D-043): RDS gives `CREATEROLE CREATEDB`, no
superuser and no BYPASSRLS. The roles and database it creates must migrate and keep Row-Level Security intact."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import asyncpg
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from docextract import cli
from docextract.config import Settings
from docextract.db.bootstrap import BootstrapError, bootstrap_database
from docextract.db.migrate import migrate
from docextract.doctor import Status, run_doctor
from docextract.plugins import load_plugins

from .conftest import _HOST, _PORT, SUPERUSER_DSN, make_settings

MASTER, MASTER_PASSWORD = "rds_like_master", "master-pw"
SUFFIX = uuid.uuid4().hex[:6]
ADMIN, APP, DB = f"bs_admin_{SUFFIX}", f"bs_app_{SUFFIX}", f"bs_db_{SUFFIX}"


def _url(user: str, password: str) -> str:
    return f"postgresql+asyncpg://{user}:{password}@{_HOST}:{_PORT}/{DB}"


def _settings(admin_pw: str = "admin-pw", app_pw: str = "app-pw") -> Settings:
    return make_settings(
        database_url=_url(APP, app_pw),
        admin_database_url=_url(ADMIN, admin_pw),
        bootstrap_user=MASTER,
        bootstrap_password=SecretStr(MASTER_PASSWORD),
    )


@pytest.fixture
async def rds_like_master() -> AsyncIterator[None]:
    superuser = await asyncpg.connect(SUPERUSER_DSN)
    await superuser.execute(f"DROP ROLE IF EXISTS {MASTER}")
    await superuser.execute(
        f"CREATE ROLE {MASTER} LOGIN CREATEROLE CREATEDB NOSUPERUSER NOBYPASSRLS PASSWORD '{MASTER_PASSWORD}'"
    )
    try:
        yield
    finally:
        await superuser.execute(f'DROP DATABASE IF EXISTS "{DB}" WITH (FORCE)')
        for role in (APP, ADMIN, MASTER):
            await superuser.execute(f"DROP ROLE IF EXISTS {role}")
        await superuser.close()


async def test_bootstrap_as_a_master_user_without_superuser_or_bypassrls(rds_like_master: None) -> None:
    settings = _settings()
    report = await bootstrap_database(settings, master_user=MASTER, master_password=MASTER_PASSWORD)
    assert report.created == [ADMIN, APP, f"database {DB}"]
    assert report.updated == []

    superuser = await asyncpg.connect(SUPERUSER_DSN)
    try:
        roles = {
            row["rolname"]: (row["rolsuper"], row["rolbypassrls"], row["rolcreaterole"], row["rolcreatedb"])
            for row in await superuser.fetch(
                "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb FROM pg_roles "
                "WHERE rolname = ANY($1)",
                [ADMIN, APP],
            )
        }
        owner = await superuser.fetchval("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = $1", DB)
        app_in_admin = await superuser.fetchval("SELECT pg_has_role($1, $2, 'MEMBER')", APP, ADMIN)
    finally:
        await superuser.close()
    assert roles == {ADMIN: (False, False, False, False), APP: (False, False, False, False)}
    assert owner == ADMIN
    assert app_in_admin is False

    await migrate(settings)
    results = {result.name: result for result in await run_doctor(settings, load_plugins(settings))}
    for name in ("database.app", "database.admin", "migrations", "rls.app_role", "rls.tenant_tables", "rls.admin_role"):
        assert results[name].status is Status.OK, results[name]

    # The app role can't create objects in the schema; the admin role owns it all.
    app = await asyncpg.connect(_url(APP, "app-pw").replace("+asyncpg", ""))
    try:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await app.execute("CREATE TABLE sneaky (id int)")
    finally:
        await app.close()


async def test_running_again_resets_passwords_and_keeps_the_database(rds_like_master: None) -> None:
    await bootstrap_database(_settings(), master_user=MASTER, master_password=MASTER_PASSWORD)
    await migrate(_settings())
    rotated = _settings(admin_pw="admin-pw-2", app_pw="app-pw-2")
    report = await bootstrap_database(rotated, master_user=MASTER, master_password=MASTER_PASSWORD)
    assert report.created == []
    assert report.updated == [ADMIN, APP]
    connection = await asyncpg.connect(_url(APP, "app-pw-2").replace("+asyncpg", ""))
    try:
        assert await connection.fetchval("SELECT count(*) FROM alembic_version") >= 1
    finally:
        await connection.close()


async def test_misconfigured_urls_are_refused() -> None:
    same = make_settings(database_url=_url("same", "x"), admin_database_url=_url("same", "x"))
    with pytest.raises(BootstrapError, match="must be different"):
        await bootstrap_database(same, master_user=MASTER, master_password="x")
    master_as_admin = make_settings(database_url=_url(APP, "x"), admin_database_url=_url(MASTER, "x"))
    with pytest.raises(BootstrapError, match="can't be the admin or app role"):
        await bootstrap_database(master_as_admin, master_user=MASTER, master_password="x")
    other_db = make_settings(
        database_url=_url(APP, "x"), admin_database_url=_url(ADMIN, "x").replace(f"/{DB}", "/elsewhere")
    )
    with pytest.raises(BootstrapError, match="different databases"):
        await bootstrap_database(other_db, master_user=MASTER, master_password="x")


def test_the_command_needs_the_master_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_load_settings", lambda: make_settings())
    result = CliRunner().invoke(cli.main, ["bootstrap-db"])
    assert result.exit_code == 2
    assert "DOCEXTRACT_BOOTSTRAP_PASSWORD" in result.output


def test_the_command_reports_what_it_did(monkeypatch: pytest.MonkeyPatch, rds_like_master: None) -> None:
    monkeypatch.setattr(cli, "_load_settings", _settings)
    result = CliRunner().invoke(cli.main, ["bootstrap-db"])
    assert result.exit_code == 0, result.output
    assert f"Created {ADMIN}" in result.output
    assert "Next: docextract migrate" in result.output

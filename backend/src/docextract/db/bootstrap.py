"""`docextract bootstrap-db`: the two database roles and the database on a managed PostgreSQL (RDS, Cloud SQL, Azure),
created as its master user — what deploy/postgres/init/01-roles.sh does for the bundled PostgreSQL.

Managed services give no superuser: the master user has CREATEROLE and CREATEDB but not BYPASSRLS, which is why the
admin role passes Row-Level Security through policies instead (D-043). Names, passwords, host and TLS options come from
`DOCEXTRACT_ADMIN_DATABASE_URL` (the admin role, which will own the tables) and `DOCEXTRACT_DATABASE_URL` (the app
role); the master user's credentials from `DOCEXTRACT_BOOTSTRAP_USER` / `DOCEXTRACT_BOOTSTRAP_PASSWORD`. Idempotent:
existing roles get their password from the URLs again (rotation), an existing database keeps its data.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit, urlunsplit

import asyncpg

from docextract.config import Settings
from docextract.db.tls import asyncpg_url_and_ssl


class BootstrapError(RuntimeError):
    pass


@dataclass
class BootstrapReport:
    database: str
    created: list[str] = field(default_factory=list)  # roles and the database created now
    updated: list[str] = field(default_factory=list)  # existing roles whose password was set again


@dataclass(frozen=True)
class _Login:
    user: str
    password: str
    database: str


def _login(url: str, what: str) -> _Login:
    parts = urlsplit(url)
    if not parts.username or parts.password is None:
        raise BootstrapError(f"{what} needs a user name and a password")
    database = parts.path.lstrip("/")
    if not database:
        raise BootstrapError(f"{what} names no database")
    return _Login(unquote(parts.username), unquote(parts.password), unquote(database))


def _on_database(url: str, database: str) -> str:
    """`url`'s server (TLS parameters kept) on another database, without credentials, for asyncpg.connect."""
    parts = urlsplit(url)
    host = parts.hostname or "localhost"
    netloc = f"[{host}]" if ":" in host else host
    netloc = f"{netloc}:{parts.port}" if parts.port else netloc
    return urlunsplit(("postgresql", netloc, f"/{database}", parts.query, ""))


async def _connect(url: str, user: str, password: str, database: str, ca_pem: str | None) -> asyncpg.Connection:
    plain, tls = asyncpg_url_and_ssl(_on_database(url, database), ca_pem)
    kwargs: dict[str, object] = {"user": user, "password": password, "timeout": 10}
    if tls is not None:
        kwargs["ssl"] = tls
    return await asyncpg.connect(plain, **kwargs)


async def _execute_formatted(connection: asyncpg.Connection, template: str, *args: str) -> None:
    """Run a utility statement built by the server's `format()` (%I identifiers, %L literals): utility statements
    take no bind parameters, and this keeps quoting out of Python."""
    placeholders = ", ".join(f"${index}::text" for index in range(1, len(args) + 1))
    statement = await connection.fetchval(f"SELECT format('{template}', {placeholders})", *args)
    await connection.execute(statement)


async def bootstrap_database(
    settings: Settings, *, master_user: str, master_password: str, maintenance_db: str = "postgres"
) -> BootstrapReport:
    admin_url = settings.require_admin_database_url()
    admin = _login(admin_url, "DOCEXTRACT_ADMIN_DATABASE_URL")
    app = _login(settings.database_url, "DOCEXTRACT_DATABASE_URL")
    if admin.database != app.database:
        raise BootstrapError(
            f"DOCEXTRACT_DATABASE_URL and DOCEXTRACT_ADMIN_DATABASE_URL name different databases "
            f"({app.database!r}, {admin.database!r})"
        )
    if admin.user == app.user:
        raise BootstrapError("the admin and app roles must be different (Row-Level Security relies on it)")
    if master_user in (admin.user, app.user):
        raise BootstrapError(f"the master user {master_user!r} can't be the admin or app role; name separate roles")
    report = BootstrapReport(database=admin.database)
    ca_pem = settings.database_ca_cert_pem

    master = await _connect(admin_url, master_user, master_password, maintenance_db, ca_pem)
    try:
        roles = (
            (admin, "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"),
            (app, "LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"),
        )
        for login, attributes in roles:
            exists = await master.fetchval("SELECT 1 FROM pg_roles WHERE rolname = $1", login.user)
            if exists:
                # Attributes stay as they are (a CREATEROLE user can't take away BYPASSRLS); the password is reset.
                await _execute_formatted(master, "ALTER ROLE %I WITH LOGIN PASSWORD %L", login.user, login.password)
                report.updated.append(login.user)
            else:
                await _execute_formatted(
                    master, f"CREATE ROLE %I WITH {attributes} PASSWORD %L", login.user, login.password
                )
                report.created.append(login.user)
        if await master.fetchval("SELECT pg_has_role($1, $2, 'MEMBER')", app.user, admin.user):
            raise BootstrapError(f"the app role {app.user!r} is a member of the admin role {admin.user!r}; revoke it")

        # Owning a database needs SET ROLE on the owner. PostgreSQL 16 makes a CREATEROLE user an administrator of the
        # roles it creates, but without SET; it may grant itself SET. Without INHERIT the master user doesn't pick up
        # the admin role's `admin_access` policies.
        if int(await master.fetchval("SHOW server_version_num")) >= 160000:
            if not await master.fetchval("SELECT pg_has_role(current_user, $1, 'SET')", admin.user):
                await _execute_formatted(master, "GRANT %I TO CURRENT_USER WITH INHERIT FALSE, SET TRUE", admin.user)
        elif not await master.fetchval("SELECT pg_has_role(current_user, $1, 'MEMBER')", admin.user):
            await _execute_formatted(master, "GRANT %I TO CURRENT_USER", admin.user)

        owner = await master.fetchval(
            "SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = $1", admin.database
        )
        if owner is None:
            await _execute_formatted(master, "CREATE DATABASE %I OWNER %I", admin.database, admin.user)
            report.created.append(f"database {admin.database}")
        elif owner != admin.user:
            await _execute_formatted(master, "ALTER DATABASE %I OWNER TO %I", admin.database, admin.user)
        await _execute_formatted(master, "REVOKE ALL ON DATABASE %I FROM PUBLIC", admin.database)
        await _execute_formatted(master, "GRANT CONNECT, TEMPORARY ON DATABASE %I TO %I", admin.database, app.user)
    finally:
        await master.close()

    # As the admin role (the database owner): nobody else creates objects in `public` (PostgreSQL < 15 allowed it).
    owner_connection = await _connect(admin_url, admin.user, admin.password, admin.database, ca_pem)
    try:
        await owner_connection.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    finally:
        await owner_connection.close()
    return report

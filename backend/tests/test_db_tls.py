"""Database TLS (§17): libpq's `sslmode` / `sslrootcert` reach both drivers — asyncpg (API, SQLAlchemy) and psycopg (the
Procrastinate worker) — against a TLS-only PostgreSQL (`postgres-tls-test`, test-only certificates in
deploy/postgres/test-tls/)."""

from __future__ import annotations

import os
import ssl
import stat
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import psycopg
import pytest
from pydantic import ValidationError
from sqlalchemy import text

from docextract.db.engine import Database
from docextract.db.tls import DatabaseTLSError, asyncpg_url_and_ssl, libpq_conninfo, tls_params
from docextract.queue.app import open_queue

from .conftest import make_settings, require_service

TLS_DIR = Path(__file__).resolve().parents[2] / "deploy" / "postgres" / "test-tls"
CA = TLS_DIR / "ca.crt"
OTHER_CA = TLS_DIR / "other-ca.crt"
_HOST = os.environ.get("DOCEXTRACT_TEST_PG_TLS_HOST", "127.0.0.1")
_PORT = os.environ.get("DOCEXTRACT_TEST_PG_TLS_PORT", "55433")
BASE = f"postgresql+asyncpg://postgres:postgres@{_HOST}:{_PORT}/postgres"
IS_TLS = "SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()"


@pytest.fixture(autouse=True, scope="module")
def _fixtures() -> None:
    """The certificates are generated, never committed (`make test-db` and CI create them first)."""
    if not CA.exists():
        subprocess.run([sys.executable, str(TLS_DIR.parents[2] / "scripts" / "make_test_tls.py")], check=True)


def test_ssl_is_an_alias_of_sslmode_and_unknown_modes_are_refused() -> None:
    assert tls_params("postgresql+asyncpg://u@h/db?ssl=require") == {"sslmode": "require"}
    assert tls_params("postgresql+asyncpg://u@h/db?sslmode=verify-full&ssl=disable") == {"sslmode": "verify-full"}
    assert tls_params("postgresql+asyncpg://u@h/db?application_name=x") == {}
    with pytest.raises(DatabaseTLSError, match="sslmode='strict'"):
        tls_params("postgresql+asyncpg://u@h/db?sslmode=strict")
    with pytest.raises(ValidationError, match="sslmode"):
        make_settings(database_url="postgresql+asyncpg://u:p@h/db?sslmode=strict")


def test_asyncpg_gets_libpq_semantics() -> None:
    url = "postgresql+asyncpg://u:p@h:5432/db?application_name=api&sslmode="
    assert asyncpg_url_and_ssl("postgresql+asyncpg://u@h/db") == ("postgresql+asyncpg://u@h/db", None)
    # A root certificate without a mode: libpq's default (prefer) — and asyncpg mustn't receive an unknown argument.
    assert asyncpg_url_and_ssl(f"postgresql+asyncpg://u@h/db?sslrootcert={CA}&application_name=a") == (
        "postgresql+asyncpg://u@h/db?application_name=a",
        None,
    )
    stripped, tls = asyncpg_url_and_ssl(url + "disable")
    assert (stripped, tls) == ("postgresql+asyncpg://u:p@h:5432/db?application_name=api", False)
    assert asyncpg_url_and_ssl(url + "prefer")[1] == "prefer"

    _, unverified = asyncpg_url_and_ssl(url + "require")
    assert isinstance(unverified, ssl.SSLContext)
    assert unverified.verify_mode is ssl.CERT_NONE
    assert not unverified.check_hostname

    _, chain_only = asyncpg_url_and_ssl(url + f"require&sslrootcert={CA}")
    assert isinstance(chain_only, ssl.SSLContext)
    assert chain_only.verify_mode is ssl.CERT_REQUIRED
    assert not chain_only.check_hostname

    _, full = asyncpg_url_and_ssl(url + "verify-full", CA.read_text())
    assert isinstance(full, ssl.SSLContext)
    assert full.verify_mode is ssl.CERT_REQUIRED
    assert full.check_hostname


def test_psycopg_gets_a_libpq_uri_with_the_inline_root_certificate_as_a_private_file() -> None:
    conninfo = libpq_conninfo("postgresql+asyncpg://u:p@h:5432/db?ssl=verify-full&application_name=w", CA.read_text())
    parts = urlsplit(conninfo)
    query = {key: values[0] for key, values in parse_qs(parts.query).items()}
    assert (parts.scheme, parts.netloc) == ("postgresql", "u:p@h:5432")
    assert (query["sslmode"], query["application_name"]) == ("verify-full", "w")
    root = Path(query["sslrootcert"])
    assert root.read_text() == CA.read_text()
    assert stat.S_IMODE(root.stat().st_mode) == 0o600
    # A file named in the URL wins; no TLS asked → no file.
    assert f"sslrootcert={CA}".replace("/", "%2F") in libpq_conninfo(
        f"postgresql+asyncpg://u@h/db?sslmode=verify-ca&sslrootcert={CA}", OTHER_CA.read_text()
    )
    assert "sslrootcert" not in libpq_conninfo("postgresql+asyncpg://u@h/db", CA.read_text())


def test_the_inline_root_certificate_must_be_pem() -> None:
    assert make_settings(database_ca_cert_pem=CA.read_text()).database_ca_cert_pem
    with pytest.raises(ValidationError, match="PEM"):
        make_settings(database_ca_cert_pem="/etc/ssl/rds.pem")


async def _asyncpg_is_tls(url: str, ca_pem: str | None = None) -> bool:
    db = Database(url, use_pool=False, ca_pem=ca_pem)
    try:
        async with db.engine.connect() as connection:
            return bool((await connection.execute(text(IS_TLS))).scalar_one())
    finally:
        await db.dispose()


async def _psycopg_is_tls(url: str, ca_pem: str | None = None) -> bool:
    async with await psycopg.AsyncConnection.connect(libpq_conninfo(url, ca_pem), connect_timeout=5) as connection:
        row = await (await connection.execute(IS_TLS)).fetchone()
        return bool(row and row[0])


@pytest.fixture
async def tls_server() -> str:
    try:
        async with await psycopg.AsyncConnection.connect(
            libpq_conninfo(f"{BASE}?sslmode=require"), connect_timeout=3
        ) as connection:
            await connection.execute("SELECT 1")
    except psycopg.OperationalError as exc:
        require_service("TLS PostgreSQL (postgres-tls-test)", str(exc).splitlines()[0])
    return BASE


async def test_verify_full_with_a_root_certificate_file(tls_server: str) -> None:
    url = f"{tls_server}?sslmode=verify-full&sslrootcert={CA}"
    assert await _asyncpg_is_tls(url)
    assert await _psycopg_is_tls(url)


async def test_verify_full_with_the_inline_root_certificate(tls_server: str) -> None:
    url = f"{tls_server}?sslmode=verify-full"
    assert await _asyncpg_is_tls(url, CA.read_text())
    assert await _psycopg_is_tls(url, CA.read_text())


async def test_a_server_signed_by_another_authority_is_refused(tls_server: str) -> None:
    url = f"{tls_server}?sslmode=verify-full&sslrootcert={OTHER_CA}"
    with pytest.raises(ssl.SSLCertVerificationError):
        await _asyncpg_is_tls(url)
    with pytest.raises(psycopg.OperationalError, match="certificate verify failed"):
        await _psycopg_is_tls(url)


async def test_require_encrypts_and_disable_is_turned_away(tls_server: str) -> None:
    assert await _asyncpg_is_tls(f"{tls_server}?ssl=require")
    assert await _psycopg_is_tls(f"{tls_server}?ssl=require")
    with pytest.raises(Exception, match="no encryption"):
        await _asyncpg_is_tls(f"{tls_server}?sslmode=disable")
    with pytest.raises(psycopg.OperationalError, match="no encryption"):
        await _psycopg_is_tls(f"{tls_server}?sslmode=disable")


async def test_the_worker_queue_connects_over_verified_tls(tls_server: str) -> None:
    settings = make_settings(database_url=f"{tls_server}?sslmode=verify-full", database_ca_cert_pem=CA.read_text())
    async with open_queue(settings, max_pool_size=1) as app:
        pool = app.connector._async_pool  # type: ignore[attr-defined]
        async with pool.connection() as connection:
            row = await (await connection.execute(IS_TLS)).fetchone()
    assert row == (True,)

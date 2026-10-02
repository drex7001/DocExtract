"""Shared fixtures. DB tests use a real PostgreSQL (deploy/docker-compose.test.yml locally, a service
container in CI) with the production role split: superuser creates the database, docextract_admin
migrates it, docextract_app runs the tests with Row-Level Security enforced."""

from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import tempfile
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import asyncpg
import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr

from docextract import edition
from docextract.app import create_app
from docextract.config import Settings, get_settings
from docextract.db.engine import Database
from docextract.db.migrate import migrate
from docextract.edition import EditionInfo, Licence

_HOST = os.environ.get("DOCEXTRACT_TEST_PG_HOST", "127.0.0.1")
_PORT = os.environ.get("DOCEXTRACT_TEST_PG_PORT", "55432")
TEST_DB = os.environ.get("DOCEXTRACT_TEST_DB", "docextract_test")
SUPERUSER_DSN = os.environ.get(
    "DOCEXTRACT_TEST_SUPERUSER_DSN", f"postgresql://postgres:postgres@{_HOST}:{_PORT}/postgres"
)
ADMIN_URL = os.environ.get(
    "DOCEXTRACT_TEST_ADMIN_URL", f"postgresql+asyncpg://docextract_admin:admin@{_HOST}:{_PORT}/{TEST_DB}"
)
APP_URL = os.environ.get(
    "DOCEXTRACT_TEST_APP_URL", f"postgresql+asyncpg://docextract_app:app@{_HOST}:{_PORT}/{TEST_DB}"
)
# SeaweedFS (S3) and Valkey from deploy/docker-compose.test.yml (`make test-db`).
S3_ENDPOINT = os.environ.get("DOCEXTRACT_TEST_S3_ENDPOINT", "http://127.0.0.1:58333")
S3_BUCKET = "docextract-test"
S3_OPTIONS = {
    "endpoint": S3_ENDPOINT,
    "region": "us-east-1",
    "access_key_id": "docextract-test",
    "secret_access_key": "docextract-test-secret",
    "allow_http": "true",
}
VALKEY_URL = os.environ.get("DOCEXTRACT_TEST_VALKEY_URL", "redis://127.0.0.1:56379/0")
# Local BlobStore root for every app built by make_settings (the default file:///data isn't writable here).
TEST_STORAGE_DIR = Path(tempfile.mkdtemp(prefix="docextract-test-storage-"))
TEST_SECRET = "test-secret-key-0123456789abcdef0123456789"
TEST_MASTER_KEY = "test-master-key-0123456789abcdef0123456789"

HAS_TESSERACT = shutil.which("tesseract") is not None


def require_service(name: str, reason: str) -> None:
    """Skip locally when a test service (SeaweedFS, Valkey) isn't running; in CI it's a failure."""
    if os.environ.get("CI"):
        pytest.fail(f"{name} is required in CI but unreachable: {reason}")
    pytest.skip(f"{name} not reachable ({reason}); start it with `make test-db`")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if HAS_TESSERACT or os.environ.get("CI"):
        return  # CI must run them: a missing binary there is a failure, not a skip
    skip = pytest.mark.skip(reason="tesseract not installed (apt install tesseract-ocr tesseract-ocr-osd); runs in CI")
    for item in items:
        if "requires_tesseract" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _fast_password_hashing(monkeypatch: pytest.MonkeyPatch) -> None:
    """argon2id with production parameters costs ~0.1 s per hash; tests use a cheap profile."""
    from argon2 import PasswordHasher

    monkeypatch.setattr(
        "docextract.auth.passwords._hasher", PasswordHasher(time_cost=1, memory_cost=1024, parallelism=1)
    )


@pytest.fixture(autouse=True)
def _isolated_settings_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests never read the developer's DOCEXTRACT_* environment by accident."""
    for key in list(os.environ):
        if key.startswith("DOCEXTRACT_") and not key.startswith("DOCEXTRACT_TEST_"):
            monkeypatch.delenv(key)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": APP_URL,
        "admin_database_url": ADMIN_URL,
        "secret_key": SecretStr(TEST_SECRET),
        "encryption_master_key": SecretStr(TEST_MASTER_KEY),
        "log_level": "WARNING",
        "frontend_dist_dir": Path("/nonexistent-frontend-dist"),
        "storage_url": f"file://{TEST_STORAGE_DIR}",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture
def settings() -> Settings:
    return make_settings()


def use_edition(monkeypatch: pytest.MonkeyPatch, info: EditionInfo) -> EditionInfo:
    """Run the test as `info`'s edition; apps and workers built meanwhile don't replace it (load_plugins would
    publish the edition their settings imply)."""
    monkeypatch.setattr(edition, "_current", info)
    monkeypatch.setattr(edition, "set_current", lambda _info: None)
    return info


ENTERPRISE_LICENCE = Licence(
    licence_id="lic_tests",
    licensee="Test Corp",
    seats=None,
    features=frozenset(edition.EE_FEATURES),
    issued_at=datetime(2026, 1, 1, tzinfo=UTC),
    expires_at=None,
    key_id="tests",
)


@pytest.fixture
def enterprise(monkeypatch: pytest.MonkeyPatch) -> EditionInfo:
    """A self-hosted Enterprise edition with every ee/ feature licensed."""
    return use_edition(monkeypatch, EditionInfo(ee_installed=True, licence=ENTERPRISE_LICENCE))


async def _superuser_connection() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(SUPERUSER_DSN, timeout=5)
    except (OSError, asyncpg.PostgresError) as exc:
        raise RuntimeError(
            f"Test PostgreSQL is not reachable ({exc}). Start it with `make test-db` "
            "(deploy/docker-compose.test.yml) or set DOCEXTRACT_TEST_* variables."
        ) from exc


async def recreate_database(name: str) -> None:
    connection = await _superuser_connection()
    try:
        await connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await connection.execute(f'CREATE DATABASE "{name}" OWNER docextract_admin')
        await connection.execute(f'REVOKE ALL ON DATABASE "{name}" FROM PUBLIC')
        await connection.execute(f'GRANT CONNECT, TEMPORARY ON DATABASE "{name}" TO docextract_app')
    finally:
        await connection.close()


@pytest.fixture(scope="session")
async def migrated_database() -> str:
    """A freshly created and migrated test database for the whole session."""
    await recreate_database(TEST_DB)
    await migrate(make_settings())
    return TEST_DB


@pytest.fixture(scope="session")
async def app_db(migrated_database: str) -> AsyncIterator[Database]:
    db = Database(APP_URL, pool_size=5, max_overflow=5)
    yield db
    await db.dispose()


@pytest.fixture(scope="session")
async def admin_db(migrated_database: str) -> AsyncIterator[Database]:
    db = Database(ADMIN_URL, pool_size=2, max_overflow=2)
    yield db
    await db.dispose()


_client_ips = (f"10.{(n >> 16) & 255}.{(n >> 8) & 255}.{n & 255}" for n in itertools.count(1))


@pytest.fixture
async def make_client() -> AsyncIterator[object]:
    """Factory: build an app from settings, run its lifespan, return an httpx client.

    HTTPS base URL because session cookies are `Secure`; every client gets its own IP so per-IP rate
    limits of different tests never collide. Pass `app` to share one app between clients (browsers).
    """
    stack: list[tuple[object | None, httpx.AsyncClient]] = []
    started: dict[int, object] = {}

    async def factory(app_settings: Settings | None = None, app: FastAPI | None = None) -> httpx.AsyncClient:
        application = app or create_app(app_settings or make_settings())
        lifespan = None
        if id(application) not in started:
            lifespan = application.router.lifespan_context(application)
            await lifespan.__aenter__()
            started[id(application)] = lifespan
        transport = httpx.ASGITransport(app=application, client=(next(_client_ips), 50000))
        client = httpx.AsyncClient(transport=transport, base_url="https://testserver")
        stack.append((lifespan, client))
        return client

    yield factory
    for lifespan, client in reversed(stack):
        await client.aclose()
        if lifespan is not None:
            await lifespan.__aexit__(None, None, None)  # type: ignore[attr-defined]


def unique_slug(prefix: str = "org") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def run_cli(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run the installed `docextract` console script in a subprocess (real entry point)."""
    full_env = {
        k: v for k, v in os.environ.items() if not k.startswith("DOCEXTRACT_") or k.startswith("DOCEXTRACT_TEST_")
    }
    full_env.update(env or {})
    return subprocess.run(["docextract", *args], capture_output=True, text=True, env=full_env, timeout=120, check=False)

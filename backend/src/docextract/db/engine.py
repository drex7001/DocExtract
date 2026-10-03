"""Async engine + session factory (SQLAlchemy 2.x, asyncpg). JSON/JSONB go through jsonutil so
Decimals survive the round trip."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from docextract import jsonutil
from docextract.config import Settings
from docextract.db.tls import asyncpg_url_and_ssl


class Database:
    def __init__(
        self,
        url: str,
        *,
        pool_size: int = 5,
        max_overflow: int = 5,
        use_pool: bool = True,
        ca_pem: str | None = None,
    ) -> None:
        # libpq TLS parameters in the URL become asyncpg's `ssl` argument (db/tls.py).
        url, tls = asyncpg_url_and_ssl(url, ca_pem)
        connect_args: dict[str, Any] = {"timeout": 10}
        if tls is not None:
            connect_args["ssl"] = tls
        engine_kwargs: dict[str, Any] = {
            "json_serializer": jsonutil.dumps_str,
            "json_deserializer": jsonutil.loads,
            "connect_args": connect_args,
        }
        if use_pool:
            engine_kwargs.update(pool_size=pool_size, max_overflow=max_overflow, pool_pre_ping=True)
        else:
            engine_kwargs["poolclass"] = NullPool
        self.engine: AsyncEngine = create_async_engine(url, **engine_kwargs)
        self.sessionmaker: async_sessionmaker[AsyncSession] = async_sessionmaker(self.engine, expire_on_commit=False)

    async def dispose(self) -> None:
        await self.engine.dispose()


def app_database(settings: Settings) -> Database:
    """The application role (RLS enforced). All request and task work uses this."""
    return Database(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        ca_pem=settings.database_ca_cert_pem,
    )


def admin_database(settings: Settings, *, use_pool: bool = True) -> Database:
    """The docextract_admin role (past RLS through its `admin_access` policies, D-043). Only for migrations, doctor,
    platform-admin analytics and scheduler cross-tenant tasks — always explicitly (ARCHITECTURE.md §6.3)."""
    return Database(
        settings.require_admin_database_url(),
        pool_size=2,
        max_overflow=2,
        use_pool=use_pool,
        ca_pem=settings.database_ca_cert_pem,
    )

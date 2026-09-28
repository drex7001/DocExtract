"""Application settings: one `Settings` object populated from `DOCEXTRACT_*` environment variables.

Validation fails fast with messages that name the environment variable to fix
(ARCHITECTURE.md §5; decisions D-002, D-003, D-013 in CLAUDE.md).
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import AnyHttpUrl, Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_PREFIX = "DOCEXTRACT_"

# Values starting with this prefix are only acceptable for local development; cloud mode refuses them.
DEV_INSECURE_PREFIX = "dev-insecure-"

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_PACKAGE_DIR = Path(__file__).resolve().parent
# backend/src/docextract -> backend (source checkout and the Docker image keep this layout)
_BACKEND_DIR = _PACKAGE_DIR.parents[1]
_REPO_DIR = _BACKEND_DIR.parent


def _normalize_asyncpg_url(url: str) -> str:
    scheme, rest = url.split("://", 1) if "://" in url else ("", url)
    if scheme in {"postgres", "postgresql", "postgresql+asyncpg"}:
        return f"postgresql+asyncpg://{rest}"
    raise ValueError("must be a PostgreSQL URL (postgresql+asyncpg://user:password@host:5432/db)")


def psycopg_conninfo(url: str) -> str:
    """Convert a SQLAlchemy asyncpg URL into a libpq URI for psycopg (Procrastinate's connector)."""
    parts = urlsplit(url)
    return urlunsplit(("postgresql", parts.netloc, parts.path, parts.query, parts.fragment))


def url_username(url: str) -> str:
    username = urlsplit(url).username
    if not username:
        raise ValueError(f"database URL has no username: {redact_url(url)}")
    return username


def redact_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.password is None:
        return url
    netloc = parts.netloc.replace(f":{parts.password}@", ":***@", 1)
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix=ENV_PREFIX, extra="ignore", frozen=True)

    deployment_mode: Literal["selfhost", "cloud"] = "selfhost"

    # Application role: owns no tables, no BYPASSRLS (D-003).
    database_url: str
    # docextract_admin: owns tables, BYPASSRLS. Used by migrations, doctor, scheduler cross-tenant jobs.
    admin_database_url: str | None = None
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)

    secret_key: SecretStr
    encryption_master_key: SecretStr | None = None

    public_base_url: AnyHttpUrl = AnyHttpUrl("http://localhost:8000")
    forwarded_allow_ips: str = "127.0.0.1"

    storage_url: str = "file:///data"
    storage_options_json: dict[str, str] = Field(default_factory=dict)

    billing_provider: Literal["none", "paddle"] = "none"
    email_backend: Literal["smtp", "ses", "console"] = "console"
    rate_limit_backend: Literal["postgres", "valkey"] = "postgres"
    valkey_url: SecretStr | None = None
    llm_routing_file: Path | None = None
    telemetry_enabled: bool = False  # no-op until an endpoint is chosen (D-019)
    license_key: SecretStr | None = None

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    # Built SPA (frontend/dist). None = auto-detect <repo>/frontend/dist; API-only when absent.
    frontend_dist_dir: Path | None = None
    migrations_dir: Path = _BACKEND_DIR / "migrations"

    worker_concurrency: int = Field(default=4, ge=1)
    shutdown_graceful_timeout_s: float = Field(default=120.0, gt=0)
    # Set by `docextract all`: run the Procrastinate worker inside the API process lifespan (D-022).
    embedded_worker: bool = False

    @field_validator("database_url", "admin_database_url")
    @classmethod
    def _asyncpg_url(cls, value: str | None) -> str | None:
        return None if value is None else _normalize_asyncpg_url(value)

    @field_validator("secret_key")
    @classmethod
    def _secret_key_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("must be at least 32 characters (generate one with `openssl rand -hex 32`)")
        return value

    @field_validator("public_base_url")
    @classmethod
    def _https_unless_localhost(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        # Session cookies are `__Host-` + Secure, which browsers reject over plain HTTP (D-013).
        host = (value.host or "").strip("[]")
        if value.scheme != "https" and host not in _LOCAL_HOSTS:
            raise ValueError(
                "must use https:// unless the host is localhost — browsers drop the Secure session "
                "cookie over plain HTTP. Put a TLS proxy (e.g. Caddy) in front and use its https URL"
            )
        return value

    @model_validator(mode="after")
    def _cross_field_rules(self) -> Settings:
        if self.deployment_mode == "cloud":
            for name in ("secret_key", "encryption_master_key"):
                secret = getattr(self, name)
                if secret is not None and secret.get_secret_value().startswith(DEV_INSECURE_PREFIX):
                    raise ValueError(f"{ENV_PREFIX}{name.upper()} is a development value; not allowed in cloud mode")
        if self.rate_limit_backend == "valkey" and self.valkey_url is None:
            raise ValueError(f"{ENV_PREFIX}VALKEY_URL is required when {ENV_PREFIX}RATE_LIMIT_BACKEND=valkey")
        return self

    @property
    def uses_dev_insecure_secrets(self) -> bool:
        secrets = (self.secret_key, self.encryption_master_key)
        return any(s is not None and s.get_secret_value().startswith(DEV_INSECURE_PREFIX) for s in secrets)

    @property
    def is_localhost(self) -> bool:
        return (self.public_base_url.host or "").strip("[]") in _LOCAL_HOSTS

    @property
    def resolved_frontend_dist_dir(self) -> Path | None:
        candidate = self.frontend_dist_dir or (_REPO_DIR / "frontend" / "dist")
        return candidate if (candidate / "index.html").is_file() else None

    @property
    def app_role(self) -> str:
        return url_username(self.database_url)

    def require_admin_database_url(self) -> str:
        if self.admin_database_url is None:
            raise MissingSettingError(
                f"{ENV_PREFIX}ADMIN_DATABASE_URL is not set. It must point at the docextract_admin role "
                "(table owner, BYPASSRLS) — see deploy/postgres/init/01-roles.sh."
            )
        return self.admin_database_url


class MissingSettingError(RuntimeError):
    """A setting that is optional in general is required for the requested operation."""


def format_settings_error(exc: ValidationError) -> str:
    """Render a pydantic ValidationError as actionable lines naming the environment variables."""
    lines = ["Invalid configuration:"]
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"])
        name = f"{ENV_PREFIX}{field.upper()}" if field else "(settings)"
        message = str(error["msg"]).removeprefix("Value error, ")
        if error["type"] == "missing":
            message = "is required but not set"
        lines.append(f"  - {name}: {message}")
    return "\n".join(lines)


@functools.cache
def get_settings() -> Settings:
    return Settings()  # required fields come from the environment

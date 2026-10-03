"""Application settings: one `Settings` object populated from `DOCEXTRACT_*` environment variables.

Validation fails fast with messages that name the environment variable to fix
(ARCHITECTURE.md §5; decisions D-002, D-003, D-013 in CLAUDE.md).
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import (
    AnyHttpUrl,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_PREFIX = "DOCEXTRACT_"

# Values starting with this prefix are only acceptable for local development; cloud mode refuses them.
DEV_INSECURE_PREFIX = "dev-insecure-"

_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_PACKAGE_DIR = Path(__file__).resolve().parent
# backend/src/docextract -> backend (source checkout and the Docker image keep this layout)
_BACKEND_DIR = _PACKAGE_DIR.parents[1]
_REPO_DIR = _BACKEND_DIR.parent
# Built-in template definitions + meta-schema + rule test vectors (upserted by `docextract migrate`).
TEMPLATES_DIR = _REPO_DIR / "templates"
# Synthetic evaluation fixtures (committed; the golden set in eval/golden/ is not).
SEED_FIXTURES_DIR = _REPO_DIR / "eval" / "seed"


def _normalize_asyncpg_url(url: str) -> str:
    scheme, rest = url.split("://", 1) if "://" in url else ("", url)
    if scheme in {"postgres", "postgresql", "postgresql+asyncpg"}:
        return f"postgresql+asyncpg://{rest}"
    raise ValueError("must be a PostgreSQL URL (postgresql+asyncpg://user:password@host:5432/db)")


def psycopg_conninfo(url: str, ca_pem: str | None = None) -> str:
    """Convert a SQLAlchemy asyncpg URL into a libpq URI for psycopg (Procrastinate's connector), TLS included."""
    from docextract.db.tls import libpq_conninfo

    return libpq_conninfo(url, ca_pem)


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
    # Empty variables count as unset: Compose passes `${VAR:-}` through as "" for anything not configured.
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX, extra="ignore", frozen=True, env_ignore_empty=True, populate_by_name=True
    )

    deployment_mode: Literal["selfhost", "cloud"] = "selfhost"

    # Application role: owns no tables, no BYPASSRLS (D-003).
    database_url: str
    # docextract_admin: owns tables, BYPASSRLS. Used by migrations, doctor, scheduler cross-tenant jobs.
    admin_database_url: str | None = None
    # Root certificate(s) for `sslmode=verify-full` / `verify-ca` when the URLs name no `sslrootcert` file: the PEM
    # itself (an ECS task can't mount a file; RDS signs with its own certificate authorities).
    database_ca_cert_pem: str | None = None
    # The managed PostgreSQL's master user, only for `docextract bootstrap-db` (creates the two roles and the database).
    bootstrap_user: str = "postgres"
    bootstrap_password: SecretStr | None = None
    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)

    secret_key: SecretStr
    # Envelope encryption of stored secrets (§17). Rotation: move the old value into
    # ENCRYPTION_PREVIOUS_KEYS (comma-separated), set a new one, run `docextract rotate-keys` (D-024).
    # AWS KMS key-encryption key (D-043): a key ARN; new secrets' data keys are generated and wrapped by KMS (the
    # master key, if still set, only reads values written before — `docextract rotate-keys` moves them onto KMS).
    kms_key_arn: str | None = None
    # KMS keys whose wrapped values may still be stored (comma-separated ARNs), while rotate-keys moves them.
    kms_previous_key_arns: str | None = None
    # Required unless KMS_KEY_ARN is set (declared after it: the check reads it).
    encryption_master_key: SecretStr | None = Field(default=None, validate_default=True)
    encryption_previous_keys: SecretStr | None = None

    public_base_url: AnyHttpUrl = AnyHttpUrl("http://localhost:8000")
    forwarded_allow_ips: str = "127.0.0.1"

    # file:///path | s3://bucket/prefix | gs://bucket/prefix | az://container/prefix (ARCHITECTURE.md §8.2)
    storage_url: str = "file:///data"
    # obstore configuration + HTTP client options, e.g. {"endpoint": "https://…", "region": "auto"}.
    storage_options_json: dict[str, str] = Field(default_factory=dict)
    # Endpoint browsers reach for presigned URLs when it differs from the one the API uses (D-014).
    storage_public_endpoint: str | None = None

    # Billing (§14, D-018, D-037). `none` (every self-hosted instance): no plans, nothing limited. `paddle` (cloud
    # only, from ee/): plans, entitlements and the credit ledger, subscriptions mirrored from Paddle. `fake`
    # (development and E2E; cloud refuses it): the same plans and ledger, purchases complete on a local page.
    billing_provider: Literal["none", "fake", "paddle"] = "none"
    # Plans, prices and limits (default: billing/plans.yaml); upserted into `plans` by `docextract migrate`.
    plans_file: Path | None = None
    paddle_environment: Literal["sandbox", "production"] = "sandbox"
    paddle_api_key: SecretStr | None = None
    # The secret of the Paddle notification destination (verifies `Paddle-Signature`).
    paddle_webhook_secret: SecretStr | None = None
    # Paddle.js client-side token (public; the checkout page sends it to browsers).
    paddle_client_token: str | None = None
    # The Paddle discount (dsc_…) that is the BYO-LLM add-on (40 % off the plan and top-ups, §14.2; M10).
    paddle_discount_byo_llm: str | None = None
    # `ses` is Amazon SES through its SMTP endpoint (D-018); `console` logs messages (development).
    email_backend: Literal["smtp", "ses", "console"] = "console"
    email_from: str | None = None  # default: DocExtract <no-reply@PUBLIC_BASE_URL host>
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"

    # Instance-wide OIDC login providers (D-013); a provider is enabled when its client id is set.
    oidc_google_client_id: str | None = None
    oidc_google_client_secret: SecretStr | None = None
    oidc_microsoft_client_id: str | None = None
    oidc_microsoft_client_secret: SecretStr | None = None
    oidc_microsoft_tenant: str = "common"
    oidc_generic_issuer: str | None = None
    oidc_generic_client_id: str | None = None
    oidc_generic_client_secret: SecretStr | None = None
    oidc_generic_name: str = "Single sign-on"
    rate_limit_backend: Literal["postgres", "valkey"] = "postgres"
    valkey_url: SecretStr | None = None
    # Public API limits per organization per minute (Appendix A.3; plan-adjustable from M8).
    rate_limit_org_per_min: int = Field(default=120, ge=1)
    rate_limit_uploads_per_min: int = Field(default=30, ge=1)
    # GET /v1/extractions/{id} polling has its own, larger bucket (D-014).
    rate_limit_poll_per_min: int = Field(default=600, ge=1)
    # Requests without a valid API key, per client IP.
    rate_limit_unauthenticated_per_min: int = Field(default=20, ge=1)
    # LLM routing (providers, routes, policy) and model prices; default: the files shipped in docextract/llm/.
    llm_routing_file: Path | None = None
    llm_pricing_file: Path | None = None
    # Canned answers of the Fake provider (<dir>/<case>/document.* + fake.json); default: eval/seed.
    fake_llm_dir: Path | None = SEED_FIXTURES_DIR
    # Extractions of one organization processed at the same time (§12.4); with billing, the plan's `concurrency`.
    pipeline_org_concurrency: int = Field(default=10, ge=1, le=1000)
    telemetry_enabled: bool = False  # no-op until an endpoint is chosen (D-019)
    # Webhook receivers on private / loopback networks and plain http:// (a self-hosted ERP on the LAN, D-031).
    # Cloud mode refuses it; cloud-metadata addresses stay blocked either way.
    webhook_allow_private_networks: bool = False
    # Prometheus /metrics on its own listener in every role (D-028); unset = not served.
    metrics_port: int | None = Field(default=None, ge=1, le=65535)
    metrics_host: str = "0.0.0.0"  # noqa: S104 - a container listener; publish the port privately
    # The scheduler prints queue depth as CloudWatch Embedded Metric Format lines in this namespace every minute
    # (ECS worker autoscaling, §3.3); unset = not printed.
    cloudwatch_metrics_namespace: str | None = Field(default=None, pattern=r"^[A-Za-z0-9./#:_-]{1,255}$")
    # OpenTelemetry traces over OTLP/HTTP when the standard OTEL_EXPORTER_OTLP_ENDPOINT is set (D-028; the
    # exporter reads the other OTEL_* variables itself, like the platform AWS_* ones, D-027).
    otel_exporter_otlp_endpoint: str | None = Field(default=None, validation_alias="OTEL_EXPORTER_OTLP_ENDPOINT")
    otel_service_name: str = Field(default="docextract", validation_alias="OTEL_SERVICE_NAME")
    license_key: SecretStr | None = None

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"

    # Built SPA (frontend/dist). None = auto-detect <repo>/frontend/dist; API-only when absent.
    frontend_dist_dir: Path | None = None
    migrations_dir: Path = _BACKEND_DIR / "migrations"
    templates_dir: Path = TEMPLATES_DIR

    worker_concurrency: int = Field(default=4, ge=1)
    shutdown_graceful_timeout_s: float = Field(default=120.0, gt=0)
    # Set by `docextract all`: run the Procrastinate worker inside the API process lifespan (D-022).
    embedded_worker: bool = False

    @field_validator("database_url", "admin_database_url")
    @classmethod
    def _asyncpg_url(cls, value: str | None) -> str | None:
        return None if value is None else _normalize_asyncpg_url(value)

    @field_validator("database_url", "admin_database_url", mode="after")
    @classmethod
    def _tls_parameters(cls, value: str | None) -> str | None:
        if value is not None:
            from docextract.db.tls import tls_params

            tls_params(value)  # raises on an unknown sslmode
        return value

    @field_validator("database_ca_cert_pem")
    @classmethod
    def _pem(cls, value: str | None) -> str | None:
        if value is not None and "-----BEGIN CERTIFICATE-----" not in value:
            raise ValueError("must be PEM text (-----BEGIN CERTIFICATE----- …), not a file path")
        return value

    @field_validator("storage_url")
    @classmethod
    def _storage_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme == "file":
            if parts.netloc not in ("", "localhost") or not parts.path.startswith("/") or parts.path == "/":
                raise ValueError("file:// storage needs an absolute directory, e.g. file:///data")
            return value
        if parts.scheme in ("s3", "gs", "az"):
            if not parts.netloc:
                raise ValueError(f"{parts.scheme}:// storage needs a bucket, e.g. {parts.scheme}://my-bucket/prefix")
            if parts.query or parts.fragment or "@" in parts.netloc:
                raise ValueError("put credentials and options in DOCEXTRACT_STORAGE_OPTIONS_JSON, not in the URL")
            return value
        raise ValueError("must be file:///path, s3://bucket/prefix, gs://bucket/prefix or az://container/prefix")

    @field_validator("storage_options_json", mode="before")
    @classmethod
    def _storage_options_as_strings(cls, value: object) -> object:
        # Accept JSON booleans and numbers ({"allow_http": true}); obstore takes every option as a string.
        if not isinstance(value, dict):
            return value
        converted: dict[str, str] = {}
        for key, item in value.items():
            if isinstance(item, bool):
                converted[str(key)] = "true" if item else "false"
            elif isinstance(item, (str, int, float)):
                converted[str(key)] = str(item)
            else:
                raise ValueError(f"option {key!r} must be a string, number or boolean")
        return converted

    @field_validator("storage_public_endpoint")
    @classmethod
    def _http_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError("must be an http(s):// URL, e.g. http://localhost:8333")
        return value.rstrip("/")

    @field_validator("kms_key_arn")
    @classmethod
    def _kms_key_arn(cls, value: str | None) -> str | None:
        if value is not None:
            from docextract.security.kms import key_region

            key_region(value)
        return value

    @field_validator("kms_previous_key_arns")
    @classmethod
    def _kms_previous_key_arns(cls, value: str | None) -> str | None:
        if value is not None:
            from docextract.security.kms import key_region

            for arn in value.split(","):
                if arn.strip():
                    key_region(arn.strip())
        return value

    @field_validator("encryption_master_key")
    @classmethod
    def _master_key_or_kms(cls, value: SecretStr | None, info: ValidationInfo) -> SecretStr | None:
        if value is None and info.data.get("kms_key_arn") is None:
            raise ValueError(
                f"is required (or {ENV_PREFIX}KMS_KEY_ARN for AWS KMS); generate one with `openssl rand -hex 32`"
            )
        return value

    @field_validator("secret_key", "encryption_master_key")
    @classmethod
    def _secret_key_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        if len(value.get_secret_value()) < 32:
            raise ValueError("must be at least 32 characters (generate one with `openssl rand -hex 32`)")
        return value

    @field_validator("encryption_previous_keys")
    @classmethod
    def _previous_keys_length(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and any(len(key.strip()) < 32 for key in value.get_secret_value().split(",")):
            raise ValueError("every comma-separated key must be at least 32 characters")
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
        if self.deployment_mode == "cloud" and self.webhook_allow_private_networks:
            raise ValueError(f"{ENV_PREFIX}WEBHOOK_ALLOW_PRIVATE_NETWORKS is not allowed in cloud mode")
        if self.billing_provider == "fake" and self.deployment_mode == "cloud":
            raise ValueError(f"{ENV_PREFIX}BILLING_PROVIDER=fake is for development; not allowed in cloud mode")
        if self.billing_provider == "paddle":
            if self.deployment_mode != "cloud":
                raise ValueError(
                    f"{ENV_PREFIX}BILLING_PROVIDER=paddle needs {ENV_PREFIX}DEPLOYMENT_MODE=cloud "
                    "(Paddle billing comes with ee/)"
                )
            for name in ("paddle_api_key", "paddle_webhook_secret", "paddle_client_token"):
                if getattr(self, name) is None:
                    raise ValueError(f"{ENV_PREFIX}{name.upper()} is required when {ENV_PREFIX}BILLING_PROVIDER=paddle")
        if self.rate_limit_backend == "valkey" and self.valkey_url is None:
            raise ValueError(f"{ENV_PREFIX}VALKEY_URL is required when {ENV_PREFIX}RATE_LIMIT_BACKEND=valkey")
        if self.email_backend in ("smtp", "ses") and not self.smtp_host:
            raise ValueError(f"{ENV_PREFIX}SMTP_HOST is required when {ENV_PREFIX}EMAIL_BACKEND={self.email_backend}")
        for provider in ("google", "microsoft", "generic"):
            has_id = getattr(self, f"oidc_{provider}_client_id") is not None
            has_secret = getattr(self, f"oidc_{provider}_client_secret") is not None
            if has_id != has_secret:
                name = f"{ENV_PREFIX}OIDC_{provider.upper()}"
                raise ValueError(f"{name}_CLIENT_ID and {name}_CLIENT_SECRET must be set together")
        if self.oidc_generic_client_id is not None and not self.oidc_generic_issuer:
            raise ValueError(f"{ENV_PREFIX}OIDC_GENERIC_ISSUER is required for the generic OIDC provider")
        return self

    @property
    def uses_dev_insecure_secrets(self) -> bool:
        secrets = (self.secret_key, self.encryption_master_key)
        return any(s is not None and s.get_secret_value().startswith(DEV_INSECURE_PREFIX) for s in secrets)

    @property
    def billing_enabled(self) -> bool:
        """Plans, entitlements and the credit ledger apply (a billing provider is configured)."""
        return self.billing_provider != "none"

    @property
    def public_origin(self) -> str:
        return str(self.public_base_url).rstrip("/")

    @property
    def resolved_email_from(self) -> str:
        return self.email_from or f"DocExtract <no-reply@{self.public_base_url.host or 'localhost'}>"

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

from __future__ import annotations

import pytest
from pydantic import SecretStr, ValidationError

from docextract.config import (
    MissingSettingError,
    Settings,
    format_settings_error,
    get_settings,
    psycopg_conninfo,
    redact_url,
)

from .conftest import TEST_MASTER_KEY, TEST_SECRET, make_settings

MINIMAL_ENV = {
    "DOCEXTRACT_DATABASE_URL": "postgresql://app:pw@db:5432/docextract",
    "DOCEXTRACT_SECRET_KEY": TEST_SECRET,
    "DOCEXTRACT_ENCRYPTION_MASTER_KEY": TEST_MASTER_KEY,
}


def _env(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    for key, value in {**MINIMAL_ENV, **extra}.items():
        monkeypatch.setenv(key, value)


def test_minimal_environment_loads_with_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(monkeypatch)
    settings = get_settings()
    assert settings.deployment_mode == "selfhost"
    assert settings.database_url == "postgresql+asyncpg://app:pw@db:5432/docextract"
    assert settings.storage_url == "file:///data"
    assert settings.billing_provider == "none"
    assert settings.telemetry_enabled is False
    assert settings.app_role == "app"


def test_structured_values_parse_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    _env(
        monkeypatch,
        DOCEXTRACT_DEPLOYMENT_MODE="cloud",
        DOCEXTRACT_PUBLIC_BASE_URL="https://docextract.example.com",
        DOCEXTRACT_STORAGE_OPTIONS_JSON='{"endpoint": "https://r2.example.com", "region": "auto"}',
    )
    settings = get_settings()
    assert settings.deployment_mode == "cloud"
    assert settings.storage_options_json == {"endpoint": "https://r2.example.com", "region": "auto"}


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"secret_key": SecretStr("short")}, "at least 32 characters"),
        ({"encryption_master_key": SecretStr("short")}, "DOCEXTRACT_ENCRYPTION_MASTER_KEY: must be at least 32"),
        ({"encryption_previous_keys": SecretStr("k" * 40 + ",short")}, "every comma-separated key"),
        ({"email_backend": "smtp"}, "DOCEXTRACT_SMTP_HOST is required when DOCEXTRACT_EMAIL_BACKEND=smtp"),
        ({"oidc_google_client_id": "abc"}, "must be set together"),
        (
            {"oidc_generic_client_id": "abc", "oidc_generic_client_secret": SecretStr("s")},
            "DOCEXTRACT_OIDC_GENERIC_ISSUER is required",
        ),
        ({"public_base_url": "http://docextract.example.com"}, "must use https://"),
        ({"database_url": "mysql://x@y/z"}, "must be a PostgreSQL URL"),
        ({"rate_limit_backend": "valkey"}, "VALKEY_URL is required"),
        (
            {
                "deployment_mode": "cloud",
                "public_base_url": "https://x.example.com",
                "secret_key": SecretStr("dev-insecure-" + "x" * 32),
            },
            "development value; not allowed in cloud mode",
        ),
    ],
)
def test_invalid_combinations_fail_with_actionable_messages(overrides: dict[str, object], fragment: str) -> None:
    with pytest.raises(ValidationError) as excinfo:
        make_settings(**overrides)
    assert fragment in format_settings_error(excinfo.value)


@pytest.mark.parametrize(
    "url", ["http://localhost:8000", "http://127.0.0.1:8080", "http://[::1]:8000", "https://dx.example.com"]
)
def test_http_allowed_only_for_localhost(url: str) -> None:
    assert str(make_settings(public_base_url=url).public_base_url).startswith(url.split(":")[0])


def test_missing_required_settings_name_the_env_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError) as excinfo:
        Settings()  # type: ignore[call-arg]
    message = format_settings_error(excinfo.value)
    assert "DOCEXTRACT_DATABASE_URL: is required but not set" in message
    assert "DOCEXTRACT_SECRET_KEY: is required but not set" in message
    assert "DOCEXTRACT_ENCRYPTION_MASTER_KEY: is required (or DOCEXTRACT_KMS_KEY_ARN for AWS KMS)" in message


def test_email_from_defaults_to_the_public_host() -> None:
    assert make_settings(public_base_url="https://dx.example.com").resolved_email_from == (
        "DocExtract <no-reply@dx.example.com>"
    )
    assert make_settings(email_from="Ops <ops@example.com>").resolved_email_from == "Ops <ops@example.com>"
    assert make_settings(public_base_url="https://dx.example.com/").public_origin == "https://dx.example.com"


def test_admin_url_required_on_demand() -> None:
    settings = make_settings(admin_database_url=None)
    with pytest.raises(MissingSettingError, match="DOCEXTRACT_ADMIN_DATABASE_URL"):
        settings.require_admin_database_url()


def test_dev_insecure_detection_and_localhost() -> None:
    settings = make_settings(secret_key=SecretStr("dev-insecure-" + "x" * 32))
    assert settings.uses_dev_insecure_secrets
    assert settings.is_localhost


def test_url_helpers() -> None:
    url = "postgresql+asyncpg://user:s3cret@db:5432/app?sslmode=require"
    assert psycopg_conninfo(url) == "postgresql://user:s3cret@db:5432/app?sslmode=require"
    assert "s3cret" not in redact_url(url)
    assert redact_url(url).startswith("postgresql+asyncpg://user:***@db")


def test_empty_variables_count_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compose passes `${VAR:-}` as "" for everything an operator didn't configure."""
    _env(
        monkeypatch,
        DOCEXTRACT_OIDC_GOOGLE_CLIENT_ID="",
        DOCEXTRACT_OIDC_GOOGLE_CLIENT_SECRET="",
        DOCEXTRACT_SMTP_HOST="",
        DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS="",
    )
    settings = get_settings()
    assert settings.oidc_google_client_id is None
    assert settings.smtp_host is None
    assert settings.encryption_previous_keys is None

    get_settings.cache_clear()
    monkeypatch.setenv("DOCEXTRACT_ENCRYPTION_MASTER_KEY", "")
    with pytest.raises(ValidationError) as excinfo:
        get_settings()
    assert "DOCEXTRACT_ENCRYPTION_MASTER_KEY: is required (or" in format_settings_error(excinfo.value)

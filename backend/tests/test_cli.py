from __future__ import annotations

import json

from .conftest import ADMIN_URL, APP_URL, TEST_MASTER_KEY, TEST_SECRET, run_cli

DB_ENV = {
    "DOCEXTRACT_DATABASE_URL": APP_URL,
    "DOCEXTRACT_ADMIN_DATABASE_URL": ADMIN_URL,
    "DOCEXTRACT_SECRET_KEY": TEST_SECRET,
    "DOCEXTRACT_ENCRYPTION_MASTER_KEY": TEST_MASTER_KEY,
}


def test_help_lists_every_role() -> None:
    result = run_cli("--help")
    assert result.returncode == 0
    for role in ("api", "worker", "scheduler", "all", "migrate", "create-admin", "doctor", "eval"):
        assert f"  {role} " in result.stdout, role


def test_version() -> None:
    result = run_cli("--version")
    assert result.returncode == 0
    assert result.stdout.startswith("docextract, version ")


def test_invalid_configuration_is_reported_per_variable() -> None:
    result = run_cli("migrate")
    assert result.returncode == 2
    assert "DOCEXTRACT_DATABASE_URL: is required but not set" in result.stderr
    assert "Traceback" not in result.stderr


def test_stub_commands_exit_2_with_milestone() -> None:
    admin = run_cli("create-admin")
    assert admin.returncode == 2
    assert "M2" in admin.stderr
    evaluation = run_cli("eval")
    assert evaluation.returncode == 2
    assert "M4" in evaluation.stderr


def test_migrate_is_idempotent(migrated_database: str) -> None:
    result = run_cli("migrate", env={**DB_ENV, "DOCEXTRACT_LOG_LEVEL": "WARNING"})
    assert result.returncode == 0, result.stderr
    assert "Database is up to date." in result.stdout


def test_doctor_json(migrated_database: str) -> None:
    result = run_cli("doctor", "--json", env=DB_ENV)
    checks = {item["name"]: item for item in json.loads(result.stdout)}
    assert checks["database.app"]["status"] == "ok"
    assert checks["migrations"]["status"] == "ok"
    assert checks["rls.app_role"]["status"] == "ok"
    # Exit code reflects failures (e.g. Tesseract missing on a developer machine).
    assert result.returncode == (1 if any(c["status"] == "fail" for c in checks.values()) else 0)


def test_doctor_reports_bad_config_without_traceback() -> None:
    result = run_cli("doctor")
    assert result.returncode == 1
    assert "DOCEXTRACT_SECRET_KEY" in result.stderr
    assert "Traceback" not in result.stderr


def test_scheduler_requires_admin_url() -> None:
    env = {key: value for key, value in DB_ENV.items() if key != "DOCEXTRACT_ADMIN_DATABASE_URL"}
    result = run_cli("scheduler", env=env)
    assert result.returncode == 2
    assert "DOCEXTRACT_ADMIN_DATABASE_URL" in result.stderr

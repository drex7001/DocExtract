from __future__ import annotations

import json
import os
import re
import subprocess
import uuid

from .conftest import ADMIN_URL, APP_URL, TEST_MASTER_KEY, TEST_SECRET, run_cli


def _base_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("DOCEXTRACT_") or k.startswith("DOCEXTRACT_TEST_")}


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


def test_eval_runs_offline_on_the_seed_fixtures() -> None:
    evaluation = run_cli("eval", "--model", "fake:seed", "--limit", "1")
    assert evaluation.returncode == 0, evaluation.stderr
    assert "Field accuracy" in evaluation.stdout


def test_migrate_is_idempotent(migrated_database: str) -> None:
    result = run_cli("migrate", env={**DB_ENV, "DOCEXTRACT_LOG_LEVEL": "WARNING"})
    assert result.returncode == 0, result.stderr
    assert "Database is up to date." in result.stdout


def test_migrate_check(migrated_database: str) -> None:
    """What the Helm chart's init containers wait on: 0 at head, 1 when the database isn't reachable or behind."""
    ok = run_cli("migrate", "--check", env={**DB_ENV, "DOCEXTRACT_LOG_LEVEL": "WARNING"})
    assert ok.returncode == 0, ok.stderr
    unreachable = run_cli(
        "migrate",
        "--check",
        env={**DB_ENV, "DOCEXTRACT_DATABASE_URL": "postgresql+asyncpg://nobody:x@127.0.0.1:1/none"},
    )
    assert unreachable.returncode == 1
    assert "Cannot check the migrations" in unreachable.stderr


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


def test_create_admin_reads_the_password_from_stdin(migrated_database: str) -> None:
    email = f"admin-{uuid.uuid4().hex[:8]}@example.com"
    result = subprocess.run(
        ["docextract", "create-admin", "--email", email.upper(), "--org-name", "Ops Team", "--password-stdin"],
        input="an admin passphrase\n",
        capture_output=True,
        text=True,
        env={**_base_env(), **DB_ENV},
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert f"Platform admin created: {email}" in result.stdout
    assert "(/o/ops-team" in result.stdout

    again = subprocess.run(
        ["docextract", "create-admin", "--email", email, "--password-stdin"],
        input="an admin passphrase\n",
        capture_output=True,
        text=True,
        env={**_base_env(), **DB_ENV},
        timeout=120,
        check=False,
    )
    assert again.returncode == 1
    assert "already exists" in again.stderr

    weak = subprocess.run(
        ["docextract", "create-admin", "--email", f"x{email}", "--password-stdin"],
        input="short\n",
        capture_output=True,
        text=True,
        env={**_base_env(), **DB_ENV},
        timeout=120,
        check=False,
    )
    assert weak.returncode == 2
    assert "at least 10" in weak.stderr


def test_create_admin_needs_an_email() -> None:
    result = run_cli("create-admin", env=DB_ENV)
    assert result.returncode == 2
    assert "--email" in result.stderr


def test_demo_is_refused_off_localhost_and_in_cloud() -> None:
    public = run_cli("create-admin", "--demo", env={**DB_ENV, "DOCEXTRACT_PUBLIC_BASE_URL": "https://dx.example.com"})
    assert public.returncode == 2
    assert "--insecure-demo" in public.stderr
    cloud = run_cli(
        "create-admin",
        "--demo",
        "--insecure-demo",
        env={**DB_ENV, "DOCEXTRACT_DEPLOYMENT_MODE": "cloud", "DOCEXTRACT_PUBLIC_BASE_URL": "https://dx.example.com"},
    )
    assert cloud.returncode == 2
    assert "cloud mode" in cloud.stderr


def test_demo_seed(migrated_database: str) -> None:
    result = run_cli("create-admin", "--demo", env=DB_ENV)
    assert result.returncode == 0, result.stderr
    assert "owner@example.com / password" in result.stdout
    key = re.search(r"(dx_live_[0-9A-Za-z]{32})", result.stdout)
    assert key, result.stdout
    again = run_cli("create-admin", "--demo", env=DB_ENV)
    assert again.returncode == 1
    assert "already exists" in again.stderr


def test_rotate_keys_requires_the_admin_url() -> None:
    env = {key: value for key, value in DB_ENV.items() if key != "DOCEXTRACT_ADMIN_DATABASE_URL"}
    result = run_cli("rotate-keys", env=env)
    assert result.returncode == 2
    assert "DOCEXTRACT_ADMIN_DATABASE_URL" in result.stderr


def test_rotate_keys_dry_run(migrated_database: str) -> None:
    result = run_cli("rotate-keys", "--dry-run", env=DB_ENV)
    assert result.returncode == 0, result.stderr
    assert "users.totp_secret_enc:" in result.stdout
    assert "Dry run: nothing changed." in result.stdout

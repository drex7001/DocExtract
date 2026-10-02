from __future__ import annotations

import subprocess
from pathlib import Path

import asyncpg
import pytest
from pydantic import SecretStr

from docextract import doctor
from docextract.doctor import Status, check_secrets, check_tesseract, render_text, run_doctor
from docextract.llm.base import ProviderAuthError
from docextract.llm.providers.openai_compat import OpenAICompatProvider
from docextract.plugins import PluginRegistry, load_plugins

from .conftest import ADMIN_URL, APP_URL, SUPERUSER_DSN, TEST_DB, make_settings, recreate_database


def _ctx(**overrides: object) -> doctor.DoctorContext:
    settings = make_settings(**overrides)
    return doctor.DoctorContext(settings=settings, registry=PluginRegistry(settings=settings))


def _by_name(results: list[doctor.CheckResult]) -> dict[str, doctor.CheckResult]:
    return {result.name: result for result in results}


async def test_healthy_database_passes_database_checks(migrated_database: str) -> None:
    settings = make_settings()
    results = _by_name(await run_doctor(settings, load_plugins(settings)))
    for name in (
        "database.app",
        "database.admin",
        "migrations",
        "rls.app_role",
        "rls.tenant_tables",
        "rls.admin_role",
        "queue",
    ):
        assert results[name].status is Status.OK, results[name]
    assert "docextract_app" in results["database.app"].message
    assert "admin_access policies" in results["rls.admin_role"].message


async def test_unreachable_database_fails_with_hint_and_skips_dependents() -> None:
    settings = make_settings(
        database_url="postgresql+asyncpg://x:y@127.0.0.1:1/none",
        admin_database_url="postgresql+asyncpg://x:y@127.0.0.1:1/none",
    )
    results = _by_name(await run_doctor(settings, PluginRegistry(settings=settings)))
    assert results["database.app"].status is Status.FAIL
    assert results["database.app"].hint is not None
    assert "DOCEXTRACT_DATABASE_URL" in results["database.app"].hint
    assert "y@" not in results["database.app"].message  # password redacted
    assert results["migrations"].status is Status.SKIP
    assert results["rls.app_role"].status is Status.SKIP


async def test_admin_role_as_app_role_is_rejected(migrated_database: str) -> None:
    settings = make_settings(database_url=ADMIN_URL)  # misconfiguration: RLS would not apply
    results = _by_name(await run_doctor(settings, PluginRegistry(settings=settings)))
    assert results["rls.app_role"].status is Status.FAIL
    assert "owns" in results["rls.app_role"].message
    assert "BYPASSRLS" in (results["rls.app_role"].hint or "")


async def test_an_app_role_inside_the_admin_role_is_rejected(migrated_database: str) -> None:
    """Membership in the admin role would hand the app role the admin's `admin_access` policies (D-043)."""
    role = "docextract_app_member_probe"
    superuser = await asyncpg.connect(SUPERUSER_DSN)
    try:
        await superuser.execute(f"DROP ROLE IF EXISTS {role}")
        await superuser.execute(f"CREATE ROLE {role} LOGIN PASSWORD 'probe' IN ROLE docextract_admin")
        settings = make_settings(database_url=APP_URL.replace("docextract_app:app", f"{role}:probe"))
        results = _by_name(await run_doctor(settings, PluginRegistry(settings=settings)))
        assert results["rls.app_role"].status is Status.FAIL
        assert "member of their owner" in results["rls.app_role"].message
    finally:
        await superuser.execute(f"DROP ROLE IF EXISTS {role}")
        await superuser.close()


async def test_rls_tables_the_admin_role_cannot_pass_are_reported(migrated_database: str) -> None:
    settings = make_settings()
    admin = await asyncpg.connect(ADMIN_URL.replace("postgresql+asyncpg", "postgresql"))
    try:
        await admin.execute(
            "CREATE TABLE rls_doctor_probe (id int, organization_id uuid);"
            "ALTER TABLE rls_doctor_probe ENABLE ROW LEVEL SECURITY;"
            "ALTER TABLE rls_doctor_probe FORCE ROW LEVEL SECURITY"
        )
        results = _by_name(await run_doctor(settings, PluginRegistry(settings=settings)))
        assert results["rls.admin_role"].status is Status.FAIL
        assert "rls_doctor_probe" in results["rls.admin_role"].message
        assert "docextract migrate" in (results["rls.admin_role"].hint or "")
    finally:
        await admin.execute("DROP TABLE IF EXISTS rls_doctor_probe")
        await admin.close()


async def test_unmigrated_database_fails_migration_check(migrated_database: str) -> None:
    empty_db = f"{TEST_DB}_empty"
    await recreate_database(empty_db)
    settings = make_settings(admin_database_url=ADMIN_URL.replace(TEST_DB, empty_db))
    results = _by_name(await run_doctor(settings, PluginRegistry(settings=settings)))
    assert results["migrations"].status is Status.FAIL
    assert results["migrations"].hint == "Run `docextract migrate`."


async def test_plugin_checks_run_and_crashes_become_failures(migrated_database: str) -> None:
    settings = make_settings()
    registry = PluginRegistry(settings=settings)

    async def plugin_check(ctx: doctor.DoctorContext) -> doctor.CheckResult:
        return doctor.CheckResult("plugin.custom", Status.OK, "fine")

    async def crashing_check(ctx: doctor.DoctorContext) -> doctor.CheckResult:
        raise RuntimeError("boom")

    registry.add_doctor_check(plugin_check)
    registry.add_doctor_check(crashing_check)
    results = _by_name(await run_doctor(settings, registry))
    assert results["plugin.custom"].status is Status.OK
    assert results["crashing_check"].status is Status.FAIL


async def test_secrets_check() -> None:
    ok = await check_secrets(_ctx(encryption_master_key=SecretStr("k" * 64)))
    assert ok.status is Status.OK
    dev = SecretStr("dev-insecure-" + "x" * 32)
    assert (await check_secrets(_ctx(secret_key=dev, encryption_master_key=dev))).status is Status.WARN
    exposed = await check_secrets(_ctx(secret_key=dev, public_base_url="https://dx.example.com"))
    assert exposed.status is Status.FAIL


async def test_tesseract_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    result = await check_tesseract(_ctx())
    assert result.status is Status.FAIL
    assert result.hint is not None
    assert "tesseract-ocr-osd" in result.hint


@pytest.mark.parametrize(
    ("version", "langs", "status"),
    [
        ("tesseract 5.3.4\n leptonica-1.84", "List of available languages (2):\neng\nosd\n", Status.OK),
        ("tesseract 5.3.4", "List of available languages (1):\neng\n", Status.FAIL),
        ("tesseract 3.05.02", "osd\n", Status.FAIL),
    ],
)
async def test_tesseract_versions_and_osd(
    monkeypatch: pytest.MonkeyPatch, version: str, langs: str, status: Status
) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/usr/bin/tesseract")
    monkeypatch.setattr(doctor, "_run", lambda args: version if args[-1] == "--version" else langs)
    assert (await check_tesseract(_ctx())).status is status


async def test_tesseract_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(args: list[str]) -> str:
        raise subprocess.CalledProcessError(1, args)

    monkeypatch.setattr(doctor.shutil, "which", lambda name: "/usr/bin/tesseract")
    monkeypatch.setattr(doctor, "_run", fail)
    assert (await check_tesseract(_ctx())).status is Status.FAIL


@pytest.mark.requires_tesseract
async def test_real_tesseract_has_orientation_data() -> None:
    assert (await check_tesseract(_ctx())).status is Status.OK


def test_render_text() -> None:
    text = render_text(
        [
            doctor.CheckResult("database.app", Status.OK, "connected"),
            doctor.CheckResult("tesseract", Status.FAIL, "missing", "install it"),
        ]
    )
    assert "✓ database.app" in text
    assert "✗ tesseract" in text
    assert "→ install it" in text
    assert text.endswith("1 failed, 0 warning(s)")
    assert Path  # keep import used for type hints in parametrized helpers


# ---- LLM providers (M4) ------------------------------------------------------------------------------


async def test_llm_check_warns_when_no_provider_is_configured() -> None:
    result = await doctor.check_llm(_ctx())
    assert result.status is doctor.Status.WARN
    assert "Fake provider" in result.message
    assert result.hint is not None
    assert "DOCEXTRACT_OPENAI_API_KEY" in result.hint


async def test_llm_check_fails_on_an_invalid_configuration(tmp_path: Path) -> None:
    routing = tmp_path / "llm.yaml"
    routing.write_text("routes:\n  extract:\n    - { provider: nowhere, model: m }\n")
    result = await doctor.check_llm(_ctx(llm_routing_file=routing))
    assert result.status is doctor.Status.FAIL
    assert "unknown provider 'nowhere'" in result.message
    cloud = await doctor.check_llm(_ctx(deployment_mode="cloud"))
    assert cloud.status is doctor.Status.FAIL
    assert "no LLM provider is configured" in cloud.message


async def test_llm_check_pings_every_configured_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    routing = tmp_path / "llm.yaml"
    routing.write_text(
        "providers:\n"
        "  good: { type: openai_compat, base_url: 'http://good.test/v1' }\n"
        "  bad: { type: openai_compat, base_url: 'http://bad.test/v1' }\n"
        "routes:\n"
        "  extract:\n    - { provider: good, model: m1 }\n    - { provider: bad, model: m2 }\n"
        "  escalate:\n    - { provider: good, model: m1 }\n"
    )
    pinged: list[tuple[str, str]] = []

    async def ping(self: OpenAICompatProvider, model: str) -> None:
        pinged.append((self.name, model))
        if self.name == "bad":
            raise ProviderAuthError("401: invalid key")

    monkeypatch.setattr(OpenAICompatProvider, "ping", ping)
    result = await doctor.check_llm(_ctx(llm_routing_file=routing))
    assert pinged == [("good", "m1"), ("bad", "m2")]  # each distinct (provider, model) once
    assert result.status is doctor.Status.FAIL
    assert "bad:m2: 401: invalid key" in result.message

    routing.write_text(
        "providers:\n  good: { type: openai_compat, base_url: 'http://good.test/v1' }\n"
        "routes:\n  extract:\n    - { provider: good, model: m1 }\n"
    )
    result = await doctor.check_llm(_ctx(llm_routing_file=routing))
    assert result.status is doctor.Status.OK
    assert result.message == "1 model(s) answered: good:m1"

"""The licence in the operator console and in doctor (ee/): edition, holder, seats used against seats, warnings.
Skipped in the community build."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

pytest.importorskip("docextract_ee")

from docextract import clock, doctor, edition
from docextract.db.engine import Database
from docextract.plugins import PluginRegistry
from docextract_ee.licensing.status import check_licence

from .authutil import API, ClientFactory, create_org, create_user, signed_in
from .conftest import ENTERPRISE_LICENCE, make_settings, use_edition


async def _two_members(admin_db: Database) -> None:
    await create_org(admin_db, (await create_user(admin_db), "owner"), (await create_user(admin_db), "reviewer"))


async def test_console_shows_the_licence(make_client: ClientFactory, admin_db: Database, enterprise: object) -> None:
    await _two_members(admin_db)
    operator, _ = await signed_in(make_client, admin_db, platform_admin=True)
    card = (await operator.get(f"{API}/admin/licence")).json()
    assert (card["edition"], card["state"], card["licensee"]) == ("enterprise", "valid", "Test Corp")
    assert card["seats_used"] >= 1
    assert card["features"] == ["audit_export", "custom_roles", "scim", "sso"]
    member, _ = await signed_in(make_client, admin_db)
    assert (await member.get(f"{API}/admin/licence")).status_code == 404


async def test_doctor_reports_the_licence(admin_db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    await _two_members(admin_db)
    settings = make_settings()
    admin = Database(settings.require_admin_database_url(), use_pool=False)
    try:
        ctx = doctor.DoctorContext(settings, PluginRegistry(settings=settings), admin_engine=admin.engine)
        ctx.results["migrations"] = doctor.CheckResult("migrations", doctor.Status.OK, "ok")
        assert (await check_licence(ctx)).status is doctor.Status.OK  # community: no key

        few_seats = replace(ENTERPRISE_LICENCE, seats=1, expires_at=clock.utcnow() + timedelta(days=400))
        use_edition(monkeypatch, edition.EditionInfo(ee_installed=True, licence=few_seats))
        warned = await check_licence(ctx)
        assert warned.status is doctor.Status.WARN
        assert "seats" in (warned.hint or "")

        expired = replace(ENTERPRISE_LICENCE, expires_at=clock.utcnow() - timedelta(days=30))
        use_edition(monkeypatch, edition.EditionInfo(ee_installed=True, licence=expired))
        assert (await check_licence(ctx)).status is doctor.Status.FAIL
        use_edition(monkeypatch, edition.EditionInfo(ee_installed=True, licence_error="bad signature"))
        assert (await check_licence(ctx)).status is doctor.Status.FAIL
    finally:
        await admin.dispose()

"""The configured licence (`DOCEXTRACT_LICENSE_KEY`): verified once at startup, judged against the clock whenever asked
(it can expire while the process runs), with the seat count read from the database (D-041: warn, then grace)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from docextract import clock
from docextract.config import Settings
from docextract.doctor import CheckResult, DoctorContext, Status
from docextract.edition import EditionInfo, Licence
from docextract.edition import current as current_edition
from docextract_ee.licensing.keys import trusted_keys
from docextract_ee.licensing.token import LicenceError, verify


def load_licence(settings: Settings) -> tuple[Licence | None, str | None]:
    """(licence, None) when valid, (None, reason) when a key is set but rejected, (None, None) without a key."""
    if settings.license_key is None:
        return None, None
    try:
        return verify(settings.license_key.get_secret_value(), trusted_keys()), None
    except LicenceError as exc:
        return None, str(exc)


async def seats_used(executor: AsyncSession | AsyncConnection) -> int:
    return int((await executor.execute(text("SELECT ee_licence_seats_used()"))).scalar_one())


@dataclass(frozen=True)
class LicenceReport:
    state: str  # none | valid | grace | expired | invalid
    licence: Licence | None
    error: str | None
    seats_used: int | None
    warnings: list[str]


def report(info: EditionInfo, used: int | None, now: datetime | None = None) -> LicenceReport:
    now = now or clock.utcnow()
    state = info.licence_state(now)
    licence = info.licence
    warnings = []
    if state == "invalid":
        warnings.append(f"The licence key was rejected: {info.licence_error}. Enterprise features are off.")
    elif licence is not None:
        grace_ends = licence.grace_ends_at()
        if state == "grace" and grace_ends is not None:
            warnings.append(
                f"The licence expired on {licence.expires_at:%Y-%m-%d}; Enterprise features switch off on "
                f"{grace_ends:%Y-%m-%d}. Renew the licence."
            )
        elif state == "expired":
            warnings.append(f"The licence expired on {licence.expires_at:%Y-%m-%d}; Enterprise features are off.")
        elif licence.expires_at is not None and (licence.expires_at - now).days < 30:
            warnings.append(f"The licence expires on {licence.expires_at:%Y-%m-%d}.")
        if licence.seats is not None and used is not None and used > licence.seats:
            warnings.append(f"{used} users have a membership; the licence covers {licence.seats} seats.")
    return LicenceReport(state=state, licence=licence, error=info.licence_error, seats_used=used, warnings=warnings)


async def check_licence(ctx: DoctorContext) -> CheckResult:
    name = "licence"
    info = current_edition()
    if ctx.settings.deployment_mode == "cloud":
        return CheckResult(name, Status.OK, "cloud mode: Enterprise features follow each organization's plan")
    if info.licence is None and info.licence_error is None:
        return CheckResult(name, Status.OK, "community edition (no DOCEXTRACT_LICENSE_KEY)")
    used = None
    if ctx.admin_engine is not None and ctx.passed("migrations"):
        async with ctx.admin_engine.connect() as connection:
            used = await seats_used(connection)
    result = report(info, used)
    if result.state in ("invalid", "expired"):
        return CheckResult(name, Status.FAIL, result.warnings[0], "Set a valid DOCEXTRACT_LICENSE_KEY.")
    licence = result.licence
    assert licence is not None
    seats = "unlimited seats" if licence.seats is None else f"{used if used is not None else '?'}/{licence.seats} seats"
    until = "perpetual" if licence.expires_at is None else f"until {licence.expires_at:%Y-%m-%d}"
    message = f"Enterprise licence for {licence.licensee} ({seats}, {until})"
    if result.warnings:
        return CheckResult(name, Status.WARN, message, " ".join(result.warnings))
    return CheckResult(name, Status.OK, message)

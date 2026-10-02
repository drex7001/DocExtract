"""The operator console's licence card (`GET /api/internal/admin/licence`, platform admins): edition, the licence's
holder, seats used against seats, expiry and grace, and the warnings doctor gives."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from docextract import edition
from docextract.admin.deps import PlatformAdmin
from docextract.db.engine import Database
from docextract.edition import Edition
from docextract_ee.licensing.status import report, seats_used

router = APIRouter(prefix="/admin/licence", tags=["admin"])


class LicenceOut(BaseModel):
    edition: Edition
    state: str = Field(description="none | valid | grace | expired | invalid")
    licensee: str | None
    licence_id: str | None
    seats: int | None = Field(description="Seats the licence covers; null: unlimited.")
    seats_used: int = Field(description="Users with at least one membership.")
    features: list[str]
    expires_at: datetime | None
    grace_ends_at: datetime | None
    warnings: list[str]


@router.get("", operation_id="getAdminLicence")
async def get_licence(request: Request, admin: PlatformAdmin) -> LicenceOut:
    db: Database = request.app.state.db
    async with db.sessionmaker() as session:
        used = await seats_used(session)
    info = edition.current()
    result = report(info, used)
    licence = result.licence
    return LicenceOut(
        edition=info.edition(),
        state=result.state,
        licensee=licence.licensee if licence else None,
        licence_id=licence.licence_id if licence else None,
        seats=licence.seats if licence else None,
        seats_used=used,
        features=sorted(info.ee_features()),
        expires_at=licence.expires_at if licence else None,
        grace_ends_at=licence.grace_ends_at() if licence else None,
        warnings=result.warnings,
    )

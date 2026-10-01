"""Scheduled billing work (ARCHITECTURE.md §14.4, D-018), run on the maintenance queue as the app role: cross-tenant
listings come from SECURITY DEFINER functions (ids or counts only, migration 0008) and each organization is handled
in its own tenant transaction.

- `sweep_credits` (hourly): every organization's current credit period is granted (Free's monthly 50 pages on
  the signup anniversary, annual plans' monthly pages) and what expired is written off.
- `check_ledger` (nightly): negative balances without an operator adjustment and reservations neither committed
  nor released within `SETTLE_WITHIN` are reported (log + metric). Extractions wait for providers up to 24 h
  before failing (D-015), hence the extra hour.
- `reconcile` (daily): the provider's subscriptions are read back and drift fixed (`BillingService.reconcile`).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import text

from docextract.billing import ledger
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.logs import get_logger
from docextract.observability import metrics

log = get_logger("docextract.billing")

SETTLE_WITHIN = timedelta(hours=25)
_BATCH = 500


async def org_ids(db: Database) -> list[uuid.UUID]:
    found: list[uuid.UUID] = []
    after: uuid.UUID | None = None
    while True:
        async with db.sessionmaker() as session:
            batch: list[uuid.UUID] = list(
                (
                    await session.execute(
                        text("SELECT * FROM billing_org_ids(:after, :limit)"), {"after": after, "limit": _BATCH}
                    )
                ).scalars()
            )
        found.extend(batch)
        if len(batch) < _BATCH:
            return found
        after = batch[-1]


@dataclass
class SweepReport:
    organizations: int = 0
    expired_pages: int = 0
    errors: int = 0


async def sweep_credits(db: Database, now: datetime) -> SweepReport:
    report = SweepReport()
    for org_id in await org_ids(db):
        try:
            async with tenant_session(db, org_id) as session:
                await ledger.ensure_period_grant(session, org_id, now)
                await ledger.lock_org(session, org_id)
                report.expired_pages += await ledger.expire_lots(session, org_id, now)
            report.organizations += 1
        except Exception:  # one organization's problem must not stop the others
            report.errors += 1
            log.exception("credit_sweep_failed", org_id=str(org_id))
    log.info(
        "credits_swept", organizations=report.organizations, expired_pages=report.expired_pages, errors=report.errors
    )
    return report


@dataclass
class LedgerCheck:
    violations: dict[str, int] = field(default_factory=dict)  # kind → organizations affected
    organizations: set[uuid.UUID] = field(default_factory=set)

    @property
    def ok(self) -> bool:
        return not self.violations


async def check_ledger(db: Database, now: datetime) -> LedgerCheck:
    async with db.sessionmaker() as session:
        rows = (
            await session.execute(
                text("SELECT organization_id, kind, count FROM credit_ledger_violations(:before)"),
                {"before": now - SETTLE_WITHIN},
            )
        ).all()
    check = LedgerCheck()
    for org_id, kind, count in rows:
        check.violations[kind] = check.violations.get(kind, 0) + 1
        check.organizations.add(org_id)
        log.error("credit_ledger_violation", org_id=str(org_id), kind=kind, count=int(count))
    for kind in ("negative_balance", "unsettled_reservation"):
        metrics.LEDGER_VIOLATIONS.labels(kind).set(check.violations.get(kind, 0))
    if check.ok:
        log.info("credit_ledger_ok")
    return check

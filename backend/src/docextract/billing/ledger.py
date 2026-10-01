"""The credit ledger (ARCHITECTURE.md §14.4, D-037): append-only page credits per organization.

**Lots.** Pages arrive as lots — `grant` (the plan's included pages for a credit period, plus prorated extras on
an upgrade), `topup` (bought; expire 12 months after purchase) and positive `adjust` (an operator; never expire).
Every other row draws pages from a lot (negative: `reserve`, `expire`, negative `adjust`, an extra `commit`) or
returns them (positive: `release`, a `commit` for fewer pages than reserved), pointing at it with `lot_id`. A
lot's remaining pages = its pages + its rows' pages. Reservations take from the lots that expire first. A lot is
*closed* once it has an `expire` row (plan credits don't roll over: a new period's grant expires what the
previous ones left); pages released into a closed or expired lot are expired again by the hourly sweep.

**Per extraction run** (§14.4, D-034/D-036): upload or re-run → `reserve` -N (insufficient → 402); finished →
`commit` (0 pages, or the difference when the document turned out to have a different page count); failed →
`release` +N. A template test run is charged the same way, keyed by the `tst_` run. Reservations are serialized
per organization by locking its `org_credit_locks` row.

**Credit periods.** A monthly subscription's period is its billing period; annual subscriptions, Free and plans
set by an operator get monthly periods (on the subscription start's or the organization's creation's day of the
month). Each period's grant carries a unique `reference`, so granting is idempotent; it happens when the
subscription mirror sees a new period, lazily on the first reservation of a period, and in the hourly sweep.
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.billing.credits import Charge, InsufficientCreditsError, UsageSummary
from docextract.billing.entitlements import resolve
from docextract.billing.models import LOT_TYPES, CreditEntry, Plan, Subscription
from docextract.billing.plans import FREE
from docextract.ids import uuid7
from docextract.orgs.models import Organization

# Plan credits outlive their period by a day: a renewal webhook can arrive after the period ended.
GRACE = timedelta(days=1)
TOPUP_VALIDITY_MONTHS = 12
# Expired lots are re-checked this long after their expiry (late releases land within a day).
EXPIRY_LOOKBACK = timedelta(days=30)
GRANTING_STATUSES = ("active", "trialing")
CURRENT_STATUSES = ("active", "trialing", "past_due")


def add_months(anchor: datetime, months: int) -> datetime:
    """`anchor` moved by whole months, keeping its day of the month where it exists (31 Jan + 1 → 28/29 Feb)."""
    index = anchor.month - 1 + months
    year, month = anchor.year + index // 12, index % 12 + 1
    return anchor.replace(year=year, month=month, day=min(anchor.day, calendar.monthrange(year, month)[1]))


def month_slice(anchor: datetime, now: datetime) -> tuple[datetime, datetime]:
    """The monthly period (counted from `anchor`) that contains `now`."""
    if now < anchor:
        return anchor, add_months(anchor, 1)
    months = (now.year - anchor.year) * 12 + (now.month - anchor.month)
    while add_months(anchor, months) > now:
        months -= 1
    while add_months(anchor, months + 1) <= now:
        months += 1
    return add_months(anchor, months), add_months(anchor, months + 1)


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- locking and lots --------------------------------------------------------------------------------


async def lock_org(session: AsyncSession, org_id: uuid.UUID) -> None:
    """Serialize credit changes of one organization for the rest of the transaction (§14.4)."""
    await session.execute(
        text("INSERT INTO org_credit_locks (organization_id) VALUES (:org) ON CONFLICT DO NOTHING"), {"org": org_id}
    )
    await session.execute(
        text("SELECT 1 FROM org_credit_locks WHERE organization_id = :org FOR UPDATE"), {"org": org_id}
    )


@dataclass(frozen=True)
class Lot:
    id: uuid.UUID
    entry_type: str
    pages: int
    remaining: int
    expires_at: datetime | None
    closed: bool
    reference: str | None
    note: str | None
    created_at: datetime

    def usable(self, now: datetime) -> bool:
        return not self.closed and (self.expires_at is None or self.expires_at > now)


async def lots(session: AsyncSession, org_id: uuid.UUID, now: datetime, *, include_old: bool = False) -> list[Lot]:
    """The organization's lots with what they have left, the ones that expire first first. Lots that expired
    more than `EXPIRY_LOOKBACK` ago are left out unless `include_old`."""
    child = CreditEntry.__table__.alias("child")
    lot = CreditEntry.__table__
    query = (
        select(
            lot.c.id,
            lot.c.entry_type,
            lot.c.pages,
            lot.c.expires_at,
            lot.c.reference,
            lot.c.note,
            lot.c.created_at,
            (lot.c.pages + func.coalesce(func.sum(child.c.pages), 0)).label("remaining"),
            func.coalesce(func.bool_or(child.c.entry_type == "expire"), False).label("closed"),
        )
        .select_from(lot.outerjoin(child, child.c.lot_id == lot.c.id))
        .where(
            lot.c.organization_id == org_id,
            lot.c.lot_id.is_(None),
            lot.c.entry_type.in_(LOT_TYPES),
            lot.c.pages > 0,
        )
        .group_by(lot.c.id)
        .order_by(lot.c.expires_at.asc().nulls_last(), lot.c.created_at, lot.c.id)
    )
    if not include_old:
        query = query.where(or_(lot.c.expires_at.is_(None), lot.c.expires_at > now - EXPIRY_LOOKBACK))
    rows = (await session.execute(query)).all()
    return [
        Lot(
            id=row.id,
            entry_type=row.entry_type,
            pages=row.pages,
            remaining=int(row.remaining),
            expires_at=row.expires_at,
            closed=bool(row.closed),
            reference=row.reference,
            note=row.note,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def _overdraft(session: AsyncSession, org_id: uuid.UUID) -> int:
    """Pages drawn without a lot (a commit or an adjustment beyond the balance): ≤ 0."""
    total = (
        await session.execute(
            select(func.coalesce(func.sum(CreditEntry.pages), 0)).where(
                CreditEntry.organization_id == org_id,
                CreditEntry.lot_id.is_(None),
                CreditEntry.pages < 0,
            )
        )
    ).scalar_one()
    return int(total)


async def balance(session: AsyncSession, org_id: uuid.UUID, now: datetime) -> int:
    """Pages the organization can still use: what its usable lots have left, less any overdraft."""
    usable = sum(lot.remaining for lot in await lots(session, org_id, now) if lot.usable(now) and lot.remaining > 0)
    return usable + await _overdraft(session, org_id)


def _row(org_id: uuid.UUID, entry_type: str, pages: int, now: datetime, **fields: object) -> CreditEntry:
    return CreditEntry(id=uuid7(), organization_id=org_id, entry_type=entry_type, pages=pages, created_at=now, **fields)


def _charge_fields(charge: Charge | None) -> dict[str, object]:
    if charge is None:
        return {}
    return {"extraction_id": charge.extraction_id, "run": charge.run, "template_test_id": charge.template_test_id}


async def _draw(
    session: AsyncSession,
    org_id: uuid.UUID,
    pages: int,
    *,
    entry_type: str,
    now: datetime,
    charge: Charge | None = None,
    overdraft: bool = False,
    note: str | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> None:
    """Take `pages` from the usable lots, soonest-expiring first; what they can't cover is recorded without a lot
    when `overdraft` (the caller checked the balance otherwise)."""
    left = pages
    extra = {**_charge_fields(charge), "note": note, "actor_user_id": actor_user_id}
    for lot in await lots(session, org_id, now):
        if left == 0:
            break
        if not lot.usable(now) or lot.remaining <= 0:
            continue
        take = min(lot.remaining, left)
        session.add(_row(org_id, entry_type, -take, now, lot_id=lot.id, **extra))
        left -= take
    if left and overdraft:
        session.add(_row(org_id, entry_type, -left, now, **extra))
    await session.flush()


# ---- grants ------------------------------------------------------------------------------------------


async def has_lot(session: AsyncSession, org_id: uuid.UUID, reference: str) -> bool:
    found = (
        await session.execute(
            select(CreditEntry.id).where(
                CreditEntry.organization_id == org_id,
                CreditEntry.entry_type.in_(("grant", "topup")),
                CreditEntry.reference == reference,
            )
        )
    ).first()
    return found is not None


async def add_lot(
    session: AsyncSession,
    org_id: uuid.UUID,
    *,
    entry_type: str,
    pages: int,
    reference: str | None,
    expires_at: datetime | None,
    now: datetime,
    note: str | None = None,
    actor_user_id: uuid.UUID | None = None,
) -> bool:
    """A new lot; False (nothing written) when a lot with this reference exists already."""
    if pages <= 0 or (reference is not None and await has_lot(session, org_id, reference)):
        return False
    session.add(
        _row(
            org_id,
            entry_type,
            pages,
            now,
            reference=reference,
            expires_at=expires_at,
            note=note,
            actor_user_id=actor_user_id,
        )
    )
    await session.flush()
    return True


async def expire_lots(session: AsyncSession, org_id: uuid.UUID, now: datetime, *, plan_grants: bool = False) -> int:
    """Expire what's left in lots past their expiry, in closed lots that got pages back — and, with
    `plan_grants`, in every open plan grant (a new credit period started). Returns the pages expired."""
    expired = 0
    for lot in await lots(session, org_id, now):
        due = lot.closed or (lot.expires_at is not None and lot.expires_at <= now)
        if plan_grants and lot.entry_type == "grant":
            due = True
        if due and lot.remaining > 0:
            session.add(_row(org_id, "expire", -lot.remaining, now, lot_id=lot.id))
            expired += lot.remaining
    await session.flush()
    return expired


@dataclass(frozen=True)
class CreditPeriod:
    start: datetime
    end: datetime
    plan: Plan
    included_pages: int
    grant_pages: int  # 0: nothing to grant (a subscription waiting for payment)
    reference: str
    subscription: Subscription | None


async def current_subscription(session: AsyncSession, org_id: uuid.UUID) -> Subscription | None:
    """The organization's latest subscription that isn't canceled."""
    return (
        await session.execute(
            select(Subscription)
            .where(Subscription.organization_id == org_id, Subscription.status != "canceled")
            .order_by(Subscription.created_at.desc(), Subscription.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def current_period(session: AsyncSession, org_id: uuid.UUID, now: datetime) -> CreditPeriod:
    org = (
        await session.execute(
            select(Organization.created_at, Organization.plan_id, Organization.plan_overrides).where(
                Organization.id == org_id
            )
        )
    ).one()
    sub = await current_subscription(session, org_id)
    if (
        sub is not None
        and sub.status in CURRENT_STATUSES
        and sub.current_period_start is not None
        and sub.current_period_end is not None
    ):
        plan = await session.get(Plan, sub.plan_id)
        assert plan is not None
        included = resolve(plan, org.plan_overrides).included_pages or 0
        if sub.billing_interval == "year":
            moment = min(now, sub.current_period_end - timedelta(microseconds=1))
            start, end = month_slice(sub.current_period_start, moment)
            end = min(end, sub.current_period_end)
        else:
            start, end = sub.current_period_start, sub.current_period_end
        return CreditPeriod(
            start=start,
            end=end,
            plan=plan,
            included_pages=included,
            grant_pages=included if sub.status in GRANTING_STATUSES else 0,
            reference=f"sub:{sub.provider_subscription_id}:{_stamp(start)}",
            subscription=sub,
        )
    query = select(Plan).where(Plan.id == org.plan_id) if org.plan_id else select(Plan).where(Plan.key == FREE)
    plan = (await session.execute(query)).scalar_one()
    included = resolve(plan, org.plan_overrides).included_pages or 0
    start, end = month_slice(org.created_at, now)
    return CreditPeriod(
        start=start,
        end=end,
        plan=plan,
        included_pages=included,
        grant_pages=included,
        reference=f"plan:{plan.key}:{_stamp(start)}",
        subscription=None,
    )


async def ensure_period_grant(session: AsyncSession, org_id: uuid.UUID, now: datetime) -> CreditPeriod:
    """Grant the current credit period's included pages unless that happened already; the previous periods'
    plan credits expire with it (no rollover, §14.2)."""
    period = await current_period(session, org_id, now)
    if period.grant_pages > 0 and not await has_lot(session, org_id, period.reference):
        await lock_org(session, org_id)
        if not await has_lot(session, org_id, period.reference):
            await expire_lots(session, org_id, now, plan_grants=True)
            await add_lot(
                session,
                org_id,
                entry_type="grant",
                pages=period.grant_pages,
                reference=period.reference,
                expires_at=period.end + GRACE,
                now=now,
                note=f"{period.plan.name} plan",
            )
    return period


async def topup(
    session: AsyncSession, org_id: uuid.UUID, *, pages: int, reference: str, purchased_at: datetime, now: datetime
) -> bool:
    await lock_org(session, org_id)
    return await add_lot(
        session,
        org_id,
        entry_type="topup",
        pages=pages,
        reference=reference,
        expires_at=add_months(purchased_at, TOPUP_VALIDITY_MONTHS),
        now=now,
        note="Top-up",
    )


async def adjust(
    session: AsyncSession, org_id: uuid.UUID, *, pages: int, note: str, actor_user_id: uuid.UUID | None, now: datetime
) -> None:
    """An operator's correction: positive pages become a lot that never expires; negative ones are taken from the
    lots (beyond the balance, recorded as an overdraft)."""
    await lock_org(session, org_id)
    if pages > 0:
        await add_lot(
            session,
            org_id,
            entry_type="adjust",
            pages=pages,
            reference=None,
            expires_at=None,
            now=now,
            note=note,
            actor_user_id=actor_user_id,
        )
    elif pages < 0:
        await _draw(
            session,
            org_id,
            -pages,
            entry_type="adjust",
            now=now,
            overdraft=True,
            note=note,
            actor_user_id=actor_user_id,
        )


# ---- the Credits implementation ----------------------------------------------------------------------


def _charge_filter(charge: Charge) -> object:
    if charge.template_test_id is not None:
        return CreditEntry.template_test_id == charge.template_test_id
    return and_(
        CreditEntry.extraction_id == charge.extraction_id,
        CreditEntry.run == charge.run,
        CreditEntry.template_test_id.is_(None),
    )


async def _charge_rows(session: AsyncSession, org_id: uuid.UUID, charge: Charge) -> Sequence[CreditEntry]:
    return (
        (
            await session.execute(
                select(CreditEntry)
                .where(
                    CreditEntry.organization_id == org_id,
                    CreditEntry.entry_type.in_(("reserve", "commit", "release")),
                    _charge_filter(charge),  # type: ignore[arg-type]
                )
                .order_by(CreditEntry.created_at, CreditEntry.id)
            )
        )
        .scalars()
        .all()
    )


class LedgerCredits:
    """`Credits` backed by the ledger (billing on)."""

    async def reserve(self, session: AsyncSession, *, org_id: uuid.UUID, charge: Charge, pages: int) -> None:
        now = clock.utcnow()
        await lock_org(session, org_id)
        await ensure_period_grant(session, org_id, now)
        available = await balance(session, org_id, now)
        if available < pages:
            raise InsufficientCreditsError(pages, max(available, 0))
        await _draw(session, org_id, pages, entry_type="reserve", now=now, charge=charge)

    async def commit(self, session: AsyncSession, *, org_id: uuid.UUID, charge: Charge, pages: int) -> None:
        now = clock.utcnow()
        rows = await _charge_rows(session, org_id, charge)
        if any(row.entry_type != "reserve" for row in rows):
            return  # settled already
        reserves = [row for row in rows if row.entry_type == "reserve"]
        delta = pages - sum(-row.pages for row in reserves)
        fields = _charge_fields(charge)
        if delta == 0:
            session.add(_row(org_id, "commit", 0, now, **fields))
        elif delta < 0:  # fewer pages than reserved: give the rest back to the lots it came from
            left = -delta
            for row in reversed(reserves):
                back = min(-row.pages, left)
                if back:
                    session.add(_row(org_id, "commit", back, now, lot_id=row.lot_id, **fields))
                    left -= back
        else:  # more pages than reserved: take them too (never refused: the work is done)
            await lock_org(session, org_id)
            await _draw(session, org_id, delta, entry_type="commit", now=now, charge=charge, overdraft=True)
        await session.flush()

    async def release(self, session: AsyncSession, *, org_id: uuid.UUID, charge: Charge) -> None:
        now = clock.utcnow()
        rows = await _charge_rows(session, org_id, charge)
        if any(row.entry_type != "reserve" for row in rows):
            return
        fields = _charge_fields(charge)
        for row in rows:
            session.add(_row(org_id, "release", -row.pages, now, lot_id=row.lot_id, **fields))
        await session.flush()

    async def usage(self, session: AsyncSession, *, org_id: uuid.UUID, now: datetime) -> UsageSummary:
        period = await ensure_period_grant(session, org_id, now)
        used = (
            await session.execute(
                select(func.coalesce(func.sum(CreditEntry.pages), 0)).where(
                    CreditEntry.organization_id == org_id,
                    CreditEntry.entry_type.in_(("reserve", "commit", "release")),
                    CreditEntry.created_at >= period.start,
                    CreditEntry.created_at < period.end,
                )
            )
        ).scalar_one()
        return UsageSummary(
            period_start=period.start,
            period_end=period.end,
            pages_used=-int(used),
            pages_included=period.included_pages,
            credits_remaining=await balance(session, org_id, now),
            unlimited=False,
        )

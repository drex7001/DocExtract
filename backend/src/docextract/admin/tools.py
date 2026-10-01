"""Operator tools (§15.2): read-only impersonation, credit adjustments, plan overrides, re-queuing failed
documents and the provider kill-switch. Every one is audited (D-039): actions on an organization in *its* audit
log — its owners and admins see that an operator looked or changed something — which the console's operator log
also lists (actions `operator.*`); the kill-switch, which concerns no organization, as a platform entry.

Changes run as the app role inside the organization's tenant transaction (the same code paths as the product);
only cross-tenant reads use the admin role.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.audit.models import AuditLogEntry
from docextract.audit.service import record
from docextract.auth.models import User, UserSession
from docextract.billing import ledger
from docextract.billing.credits import Credits
from docextract.billing.models import Plan
from docextract.billing.plans import FEATURES, LIMIT_NAMES
from docextract.db.engine import Database
from docextract.db.rls import scoped_session, tenant_session
from docextract.errors import APIError
from docextract.extractions import actions
from docextract.extractions.models import Extraction
from docextract.ids import encode_public_id
from docextract.orgs.models import Organization
from docextract.queue.jobqueue import JobQueue
from docextract.templates.service import version_by_id

IMPERSONATION_TTL = dt.timedelta(hours=1)
REQUEUE_LIMIT = 200


async def operator_record(
    session: AsyncSession, action: str, org_id: uuid.UUID | None, operator: User | Any, **meta: Any
) -> None:
    """An `operator.*` audit entry; the operator's email travels in `meta` (they aren't a member)."""
    await record(
        session,
        f"operator.{action}",
        organization_id=org_id,
        actor_user_id=operator.id,
        meta={"operator": operator.email, **meta},
    )


# ---- impersonation ------------------------------------------------------------------------------------


async def start_impersonation(
    db: Database, operator: Any, session_id: uuid.UUID, org_id: uuid.UUID, now: dt.datetime
) -> tuple[str, dt.datetime]:
    """View `org_id` read-only for an hour from this browser session; returns its slug and the end time."""
    expires = now + IMPERSONATION_TTL
    async with tenant_session(db, org_id) as session:
        organization = await session.get(Organization, org_id)
        if organization is None:
            raise APIError(404, "not_found", "Organization not found.")
        slug = organization.slug
        await operator_record(session, "impersonation_started", org_id, operator, until=expires.isoformat())
    async with scoped_session(db, user_id=operator.id) as session:
        await session.execute(
            update(UserSession)
            .where(UserSession.id == session_id)
            .values(impersonated_org_id=org_id, impersonation_expires_at=expires)
        )
    return slug, expires


async def stop_impersonation(db: Database, operator: Any, session_id: uuid.UUID) -> None:
    async with scoped_session(db, user_id=operator.id) as session:
        row = await session.get(UserSession, session_id)
        org_id = row.impersonated_org_id if row is not None else None
        if row is None or org_id is None:
            return
        row.impersonated_org_id = None
        row.impersonation_expires_at = None
    async with tenant_session(db, org_id) as session:
        await operator_record(session, "impersonation_ended", org_id, operator)


# ---- credits and plans --------------------------------------------------------------------------------


class CreditAdjustment(BaseModel):
    pages: int = Field(ge=-1_000_000, le=1_000_000, description="Added (positive) or taken (negative) pages.")
    note: str = Field(min_length=3, max_length=500, description="Why — shown in the organization's credit history.")

    @field_validator("pages")
    @classmethod
    def _not_zero(cls, value: int) -> int:
        if value == 0:
            raise ValueError("must not be 0")
        return value


async def adjust_credits(
    db: Database, operator: Any, org_id: uuid.UUID, body: CreditAdjustment, now: dt.datetime
) -> int:
    """Returns the new balance."""
    async with tenant_session(db, org_id) as session:
        if await session.get(Organization, org_id) is None:
            raise APIError(404, "not_found", "Organization not found.")
        await ledger.adjust(session, org_id, pages=body.pages, note=body.note, actor_user_id=operator.id, now=now)
        await operator_record(session, "credits_adjusted", org_id, operator, pages=body.pages, note=body.note)
        return await ledger.balance(session, org_id, now)


class PlanOverride(BaseModel):
    plan: str = Field(max_length=32, description="Any plan key, also ones not sold in the dashboard (Enterprise).")
    overrides: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "`included_pages`, `limits` (null = unlimited), `features` (replaces the plan's), `monthly_price_usd`."
        ),
    )

    @field_validator("overrides")
    @classmethod
    def _overrides(cls, value: dict[str, Any]) -> dict[str, Any]:
        unknown = set(value) - {"included_pages", "limits", "features", "monthly_price_usd"}
        if unknown:
            raise ValueError(f"unknown overrides: {', '.join(sorted(unknown))}")
        pages = value.get("included_pages")
        if pages is not None and (not isinstance(pages, int) or isinstance(pages, bool) or pages < 0):
            raise ValueError("included_pages must be a whole number ≥ 0")
        limits = value.get("limits") or {}
        if not isinstance(limits, dict) or set(limits) - set(LIMIT_NAMES):
            raise ValueError(f"limits may set: {', '.join(LIMIT_NAMES)}")
        for name, limit in limits.items():
            if limit is not None and (not isinstance(limit, int) or isinstance(limit, bool) or limit < 1):
                raise ValueError(f"limits.{name} must be a whole number ≥ 1, or null for unlimited")
        features = value.get("features")
        if features is not None and (not isinstance(features, list) or set(features) - set(FEATURES)):
            raise ValueError(f"features may list: {', '.join(FEATURES)}")
        price = value.get("monthly_price_usd")
        if price is not None:
            try:
                if Decimal(str(price)) < 0:
                    raise ValueError("monthly_price_usd must be ≥ 0")
            except InvalidOperation:
                raise ValueError("monthly_price_usd must be a decimal amount") from None
            value = {**value, "monthly_price_usd": str(price)}
        return value


async def set_plan(db: Database, operator: Any, org_id: uuid.UUID, body: PlanOverride, now: dt.datetime) -> None:
    """Set the organization's plan and overrides (Enterprise terms, §14.3). A subscription's next event sets the
    plan it pays for again; the overrides stay."""
    async with tenant_session(db, org_id) as session:
        organization = await session.get(Organization, org_id, with_for_update=True)
        if organization is None:
            raise APIError(404, "not_found", "Organization not found.")
        plan = (await session.execute(select(Plan).where(Plan.key == body.plan))).scalar_one_or_none()
        if plan is None:
            raise APIError(404, "plan_not_found", f"No plan `{body.plan}`.", plan=body.plan)
        before = {"plan_id": str(organization.plan_id) if organization.plan_id else None, **organization.plan_overrides}
        organization.plan_id = None if plan.key == "free" else plan.id
        organization.plan_overrides = body.overrides
        await session.flush()
        await ledger.ensure_period_grant(session, org_id, now)  # a new plan's period credits
        await operator_record(
            session, "plan_changed", org_id, operator, plan=plan.key, overrides=body.overrides, before=before
        )


# ---- re-queue -----------------------------------------------------------------------------------------


class RequeueIn(BaseModel):
    failure_code: str | None = Field(default=None, max_length=32, description="Only documents failed with this code.")
    since_hours: int = Field(default=24, ge=1, le=24 * 30, description="Failed within the last N hours.")
    limit: int = Field(default=50, ge=1, le=REQUEUE_LIMIT)


class RequeueResult(BaseModel):
    requeued: list[str]
    skipped: list[dict[str, str]] = Field(description="`{id, reason}`: no file any more, no credits, …")


async def failed_candidates(
    admin: AsyncSession, org_id: uuid.UUID | None, body: RequeueIn, now: dt.datetime
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    query = (
        select(Extraction.organization_id, Extraction.id)
        .where(
            Extraction.status == "failed",
            Extraction.deleted_at.is_(None),
            Extraction.completed_at >= now - dt.timedelta(hours=body.since_hours),
        )
        .order_by(Extraction.completed_at)
        .limit(body.limit)
    )
    if org_id is not None:
        query = query.where(Extraction.organization_id == org_id)
    if body.failure_code:
        query = query.where(Extraction.failure_code == body.failure_code)
    return [(row[0], row[1]) for row in (await admin.execute(query)).all()]


async def requeue(
    db: Database,
    job_queue: JobQueue,
    credits: Credits,
    operator: Any,
    candidates: list[tuple[uuid.UUID, uuid.UUID]],
    now: dt.datetime,
) -> RequeueResult:
    """Each failed document is processed again as a new run with the same template and route, like a re-run:
    its pages are reserved (and released if it fails again)."""
    result = RequeueResult(requeued=[], skipped=[])
    for org_id, extraction_id in candidates:
        public = encode_public_id("ext", extraction_id)
        try:
            async with tenant_session(db, org_id) as session:
                extraction = await actions.load(session, extraction_id, for_update=True)
                if extraction.status != "failed":
                    result.skipped.append({"id": public, "reason": f"now {extraction.status}"})
                    continue
                template = (
                    await version_by_id(session, extraction.template_version_id)
                    if extraction.template_version_id
                    else None
                )
                await actions.rerun(
                    session,
                    job_queue,
                    credits,
                    extraction=extraction,
                    template=template,
                    route="escalate" if extraction.llm_route == "escalate" else "extract",
                    actor=actions.Actor(user_id=operator.id),
                    now=now,
                )
                await operator_record(
                    session,
                    "extraction_requeued",
                    org_id,
                    operator,
                    extraction=public,
                    failure_code=extraction.failure_code,
                )
            result.requeued.append(public)
        except APIError as exc:
            result.skipped.append({"id": public, "reason": exc.message})
    return result


# ---- the kill-switch ----------------------------------------------------------------------------------


class ForceOpenIn(BaseModel):
    provider: str = Field(max_length=64)
    model: str = Field(max_length=128)
    open: bool = Field(description="True: skip this model in every route until closed again.")
    reason: str | None = Field(default=None, max_length=300)


async def force_breaker(db: Database, operator: Any, body: ForceOpenIn, now: dt.datetime) -> None:
    async with scoped_session(db, user_id=operator.id) as session:
        await session.execute(
            text(
                "INSERT INTO provider_health (provider, model, state, open_count, updated_at, forced_open, "
                "forced_reason, forced_at) VALUES (:provider, :model, 'closed', 0, :now, :open, :reason, :now) "
                "ON CONFLICT (provider, model) DO UPDATE SET forced_open = :open, forced_reason = :reason, "
                "forced_at = :now"
            ),
            {"provider": body.provider, "model": body.model, "now": now, "open": body.open, "reason": body.reason},
        )
        await operator_record(
            session,
            "provider_forced_open" if body.open else "provider_released",
            None,
            operator,
            provider=body.provider,
            model=body.model,
            reason=body.reason,
        )


# ---- the operator log ---------------------------------------------------------------------------------


class OperatorAction(BaseModel):
    id: str
    action: str
    organization: str | None = Field(description="The organization's slug, if the action concerned one.")
    operator: str | None
    meta: dict[str, Any]
    created_at: dt.datetime


async def operator_log(admin: AsyncSession, before: uuid.UUID | None, limit: int) -> list[OperatorAction]:
    query = (
        select(AuditLogEntry, Organization.slug)
        .outerjoin(Organization, Organization.id == AuditLogEntry.organization_id)
        .where(AuditLogEntry.action.like("operator.%"))
        .order_by(AuditLogEntry.id.desc())
        .limit(limit)
    )
    if before is not None:
        query = query.where(AuditLogEntry.id < before)
    return [
        OperatorAction(
            id=encode_public_id("aud", entry.id),
            action=entry.action,
            organization=slug,
            operator=entry.meta.get("operator"),
            meta={key: value for key, value in entry.meta.items() if key != "operator"},
            created_at=entry.created_at,
        )
        for entry, slug in (await admin.execute(query)).all()
    ]


async def count_members(admin: AsyncSession, org_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    from docextract.orgs.models import Membership

    if not org_ids:
        return {}
    return dict(
        (
            await admin.execute(
                select(Membership.organization_id, func.count())
                .where(Membership.organization_id.in_(org_ids))
                .group_by(Membership.organization_id)
            )
        ).all()
    )

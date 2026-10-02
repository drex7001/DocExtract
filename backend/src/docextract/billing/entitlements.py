"""Entitlements (ARCHITECTURE.md §14.3): what an organization's plan allows, resolved into one typed object that
every check uses — limits (members, custom templates, retention, concurrency, rate limits) and features.

Without billing (`DOCEXTRACT_BILLING_PROVIDER=none`, every self-hosted instance) everything is unlimited. With
billing, the organization's plan (`organizations.plan_id`; none = Free) applies, with the operator's overrides
(`plan_overrides`: `limits` merged key by key — a null value means unlimited —, `features` replacing the plan's,
`included_pages`) and the subscription's add-ons (`byo_llm`, M10). Refusals are `403 feature_not_in_plan` and
`403 plan_limit_reached` (D-037).

The `ee/` features (`sso`, `scim`, `audit_export`, `custom_roles`) additionally need the edition to provide them
(`docextract.edition`): a cloud deployment with ee/, or a self-hosted Enterprise licence that names them (D-041).
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.billing.models import Plan, Subscription
from docextract.billing.plans import FEATURES, FREE, LIMIT_NAMES
from docextract.config import Settings
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.edition import EE_FEATURES, ee_feature_enabled
from docextract.errors import APIError
from docextract.orgs.models import Organization

FEATURE_NAMES = {
    "custom_templates": "Custom templates",
    "webhooks": "Webhooks",
    "auto_classify": "Automatic classification",
    "byo_storage": "Your own storage bucket",
    "byo_llm": "Your own LLM keys",
    "priority_queue": "Priority processing",
    "sso": "SAML single sign-on",
    "scim": "SCIM provisioning",
    "audit_export": "Audit log export",
    "custom_roles": "Custom roles",
}
# Subscription add-ons and the features they bring (§14.2).
ADDON_FEATURES = {"byo_llm": frozenset({"byo_llm"})}


@dataclass(frozen=True)
class Entitlements:
    billing: bool  # plans apply; False: nothing is limited
    plan_key: str | None
    plan_name: str
    plan_id: uuid.UUID | None
    tier: int
    included_pages: int | None
    limits: dict[str, int | None]
    features: frozenset[str]
    addons: frozenset[str] = frozenset()

    def has(self, feature: str) -> bool:
        if feature in EE_FEATURES and not ee_feature_enabled(feature):
            return False
        return not self.billing or feature in self.features

    def limit(self, name: str) -> int | None:
        """None: unlimited (or, for rate limits and concurrency, the instance default)."""
        return self.limits.get(name) if self.billing else None

    def concurrency(self, default: int) -> int:
        return self.limit("concurrency") or default

    def require(self, feature: str) -> None:
        if feature in EE_FEATURES and not ee_feature_enabled(feature):
            raise APIError(
                403,
                "feature_not_in_plan",
                f"{FEATURE_NAMES.get(feature, feature)} needs DocExtract Enterprise (a licence key on self-hosted "
                "instances).",
                feature=feature,
                plan=self.plan_key,
            )
        if not self.has(feature):
            raise APIError(
                403,
                "feature_not_in_plan",
                f"{FEATURE_NAMES.get(feature, feature)} is not included in the {self.plan_name} plan. "
                "Upgrade to use it.",
                feature=feature,
                plan=self.plan_key,
            )

    def check_limit(self, name: str, used: int, *, adding: int = 1, what: str) -> None:
        """Refuse when `used + adding` would exceed the plan's `name` limit."""
        limit = self.limit(name)
        if limit is not None and used + adding > limit:
            raise APIError(
                403,
                "plan_limit_reached",
                f"The {self.plan_name} plan allows {limit} {what}; this organization has {used}. Upgrade for more.",
                limit_name=name,
                limit=limit,
                used=used,
                plan=self.plan_key,
            )


PRIORITY_JOB = 10  # Procrastinate fetches higher priorities first


def job_priority(ent: Entitlements) -> int:
    """Extraction jobs of plans with `priority_queue` (Scale and up, §14.2) jump the queue."""
    return PRIORITY_JOB if ent.billing and ent.has("priority_queue") else 0


UNLIMITED = Entitlements(
    billing=False,
    plan_key=None,
    plan_name="Unlimited",
    plan_id=None,
    tier=0,
    included_pages=None,
    limits={},
    features=frozenset(FEATURES),
)


def resolve(plan: Plan, overrides: dict[str, Any] | None, addons: frozenset[str] = frozenset()) -> Entitlements:
    overrides = overrides or {}
    limits: dict[str, int | None] = {name: plan.limits.get(name) for name in LIMIT_NAMES}
    for name, value in (overrides.get("limits") or {}).items():
        if name in LIMIT_NAMES and (value is None or (isinstance(value, int) and not isinstance(value, bool))):
            limits[name] = value
    features = overrides.get("features")
    included = overrides.get("included_pages")
    from_addons = frozenset().union(*(ADDON_FEATURES.get(addon, frozenset()) for addon in addons))
    return Entitlements(
        billing=True,
        plan_key=plan.key,
        plan_name=plan.name,
        plan_id=plan.id,
        tier=plan.tier,
        included_pages=included
        if isinstance(included, int) and not isinstance(included, bool)
        else plan.included_pages,
        limits=limits,
        features=(
            frozenset(f for f in features if f in FEATURES) if isinstance(features, list) else frozenset(plan.features)
        )
        | from_addons,
        addons=frozenset(addons),
    )


async def org_plan(session: AsyncSession, org_id: uuid.UUID) -> tuple[Plan, dict[str, Any]]:
    """The organization's plan (Free when it has none) and its overrides; inside its tenant transaction."""
    row = (
        await session.execute(
            select(Organization.plan_id, Organization.plan_overrides).where(Organization.id == org_id)
        )
    ).one_or_none()
    plan_id, overrides = (row.plan_id, row.plan_overrides) if row is not None else (None, {})
    query = select(Plan).where(Plan.id == plan_id) if plan_id is not None else select(Plan).where(Plan.key == FREE)
    plan = (await session.execute(query)).scalar_one_or_none()
    if plan is None:
        raise RuntimeError("billing is on but the plans are missing; run `docextract migrate`")
    return plan, overrides or {}


async def entitlements(session: AsyncSession, settings: Settings, org_id: uuid.UUID) -> Entitlements:
    """The organization's entitlements, read inside its tenant transaction."""
    if not settings.billing_enabled:
        return UNLIMITED
    plan, overrides = await org_plan(session, org_id)
    return resolve(plan, overrides, await subscription_addons(session, org_id))


async def subscription_addons(session: AsyncSession, org_id: uuid.UUID) -> frozenset[str]:
    """The add-ons of the organization's current subscription (its latest that isn't canceled or paused)."""
    addons = (
        await session.execute(
            select(Subscription.addons)
            .where(Subscription.organization_id == org_id, Subscription.status.not_in(("canceled", "paused")))
            .order_by(Subscription.created_at.desc(), Subscription.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    return frozenset(addons or ())


class EntitlementsCache:
    """Entitlements per organization for a few seconds, for hot paths that would otherwise read them on every
    request (the `/v1` rate limits). Plan changes reach them within `ttl_s`."""

    def __init__(self, ttl_s: float = 30.0) -> None:
        self.ttl_s = ttl_s
        self._entries: dict[uuid.UUID, tuple[float, Entitlements]] = {}

    async def get(self, db: Database, settings: Settings, org_id: uuid.UUID) -> Entitlements:
        if not settings.billing_enabled:
            return UNLIMITED
        now = time.monotonic()
        cached = self._entries.get(org_id)
        if cached is not None and now - cached[0] < self.ttl_s:
            return cached[1]
        async with tenant_session(db, org_id) as session:
            found = await entitlements(session, settings, org_id)
        if len(self._entries) > 10_000:
            self._entries.clear()
        self._entries[org_id] = (now, found)
        return found

    def forget(self, org_id: uuid.UUID) -> None:
        self._entries.pop(org_id, None)

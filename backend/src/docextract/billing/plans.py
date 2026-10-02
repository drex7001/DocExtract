"""Plans (ARCHITECTURE.md §14.2-14.3): `plans.yaml` → the `plans` table, upserted by `docextract migrate` (admin
role) like the built-in templates. A plan missing from the file is deactivated, never deleted.

`PlanCatalog` is the read side: every plan by id and key, and the reverse lookup from a provider price id to
the plan and what it buys (a monthly or annual subscription, or the plan's top-up pack).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from docextract import clock
from docextract.billing.models import Plan
from docextract.db.engine import Database
from docextract.ids import uuid7
from docextract.llm.config import LLMConfigError, interpolate

DEFAULT_PLANS_FILE = Path(__file__).resolve().parent / "plans.yaml"
FREE = "free"

Feature = Literal[
    "custom_templates",
    "webhooks",
    "auto_classify",
    "byo_storage",
    "byo_llm",
    "priority_queue",
    "sso",
    "scim",
    "audit_export",
    "custom_roles",
]
FEATURES: tuple[str, ...] = get_args(Feature)
Interval = Literal["month", "year"]
PriceKind = Literal["month", "year", "topup"]


class PlanConfigError(ValueError):
    """plans.yaml is invalid."""


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PlanLimits(_Strict):
    """A missing or null limit is unlimited (rate limits: the instance defaults)."""

    members: int | None = Field(default=None, ge=1)
    custom_templates: int | None = Field(default=None, ge=0)
    retention_days: int | None = Field(default=None, ge=1, le=3650)
    concurrency: int | None = Field(default=None, ge=1, le=1000)
    requests_per_min: int | None = Field(default=None, ge=1)
    uploads_per_min: int | None = Field(default=None, ge=1)


LIMIT_NAMES: tuple[str, ...] = tuple(PlanLimits.model_fields)


class TopupPack(_Strict):
    pages: int = Field(ge=1)
    price_usd: Decimal = Field(ge=0)


class PaddlePrices(_Strict):
    monthly: str | None = None
    annual: str | None = None
    topup: str | None = None

    @field_validator("monthly", "annual", "topup", mode="before")
    @classmethod
    def _price_id(cls, value: object) -> object:
        if value in ("", None):
            return None
        if not isinstance(value, str) or not value.startswith("pri_"):
            raise ValueError(f"must be a Paddle price id (pri_…), got {value!r}")
        return value


class PlanConfig(_Strict):
    name: str = Field(min_length=1, max_length=64)
    tier: int = Field(ge=0)
    monthly_price_usd: Decimal = Field(ge=0)
    annual_price_usd: Decimal | None = Field(default=None, ge=0)
    included_pages: int = Field(ge=0)
    self_serve: bool = True
    topup: TopupPack | None = None
    paddle: PaddlePrices = PaddlePrices()
    limits: PlanLimits = PlanLimits()
    features: list[Feature] = Field(default_factory=list)


Addon = Literal["byo_llm"]
ADDONS: tuple[str, ...] = get_args(Addon)


class AddonConfig(_Strict):
    """A subscription add-on (§14.2): `byo_llm` — the organization brings its own LLM keys and pays its own tokens,
    so the plan and its top-ups cost `discount_percent` less (a provider discount on the subscription)."""

    name: str = Field(min_length=1, max_length=64)
    discount_percent: Decimal = Field(gt=0, lt=100)


class PlansFile(_Strict):
    plans: dict[str, PlanConfig]
    addons: dict[Addon, AddonConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _shape(self) -> PlansFile:
        if FREE not in self.plans:
            raise ValueError(f"a `{FREE}` plan is required: organizations without a subscription are on it")
        for key in self.plans:
            if not key.isidentifier() or not key.islower() or len(key) > 32:
                raise ValueError(f"plan key {key!r} must be a lower-case identifier of at most 32 characters")
        tiers = [plan.tier for plan in self.plans.values()]
        if len(set(tiers)) != len(tiers):
            raise ValueError("every plan needs its own `tier`")
        return self


def load_plans(path: Path | None = None, environ: Mapping[str, str] | None = None) -> PlansFile:
    source = path or DEFAULT_PLANS_FILE
    try:
        raw = yaml.safe_load(source.read_text()) or {}
    except OSError as exc:
        raise PlanConfigError(f"cannot read plans file {source}: {exc.strerror or exc}") from None
    except yaml.YAMLError as exc:
        raise PlanConfigError(f"plans file {source} is not valid YAML: {exc}") from None
    try:
        return PlansFile.model_validate(interpolate(raw, os.environ if environ is None else environ))
    except LLMConfigError as exc:
        raise PlanConfigError(f"plans file {source}: {exc}") from None
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or '(file)'}: {error['msg']}" for error in exc.errors()
        )
        raise PlanConfigError(f"plans file {source} is invalid: {problems}") from None


@dataclass
class PlanSyncReport:
    created: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    deactivated: list[str] = field(default_factory=list)


def _columns(config: PlanConfig) -> dict[str, Any]:
    return {
        "name": config.name,
        "tier": config.tier,
        "monthly_price_usd": config.monthly_price_usd,
        "annual_price_usd": config.annual_price_usd,
        "included_pages": config.included_pages,
        "topup_pages": config.topup.pages if config.topup else None,
        "topup_price_usd": config.topup.price_usd if config.topup else None,
        "features": list(config.features),
        "limits": config.limits.model_dump(exclude_none=True),
        "paddle_price_id": config.paddle.monthly,
        "paddle_annual_price_id": config.paddle.annual,
        "paddle_topup_price_id": config.paddle.topup,
        "self_serve": config.self_serve,
        "active": True,
    }


async def sync_plans(admin_db: Database, plans: PlansFile) -> PlanSyncReport:
    """Upsert every plan in one admin transaction (idempotent)."""
    report = PlanSyncReport()
    now = clock.utcnow()
    async with admin_db.sessionmaker() as session, session.begin():
        existing = {plan.key: plan for plan in (await session.execute(select(Plan))).scalars()}
        for key, config in plans.plans.items():
            columns = _columns(config)
            row = existing.get(key)
            if row is None:
                session.add(Plan(id=uuid7(), key=key, updated_at=now, **columns))
                report.created.append(key)
            elif any(getattr(row, name) != value for name, value in columns.items()):
                for name, value in columns.items():
                    setattr(row, name, value)
                row.updated_at = now
                report.updated.append(key)
            else:
                report.unchanged.append(key)
        stale = (
            await session.execute(
                update(Plan)
                .where(Plan.key.not_in(list(plans.plans)), Plan.active.is_(True))
                .values(active=False, updated_at=now)
                .returning(Plan.key)
            )
        ).scalars()
        report.deactivated.extend(stale)
    return report


@dataclass(frozen=True)
class PriceMatch:
    plan: Plan
    kind: PriceKind


@dataclass(frozen=True)
class PlanCatalog:
    plans: tuple[Plan, ...]

    @property
    def by_id(self) -> dict[Any, Plan]:
        return {plan.id: plan for plan in self.plans}

    def get(self, key: str) -> Plan | None:
        return next((plan for plan in self.plans if plan.key == key), None)

    def free(self) -> Plan:
        plan = self.get(FREE)
        if plan is None:
            raise PlanConfigError("the `free` plan is missing; run `docextract migrate`")
        return plan

    def self_serve(self) -> list[Plan]:
        return sorted((plan for plan in self.plans if plan.active and plan.self_serve), key=lambda plan: plan.tier)


async def load_catalog(session: AsyncSession) -> PlanCatalog:
    rows = (await session.execute(select(Plan).order_by(Plan.tier))).scalars()
    return PlanCatalog(tuple(rows))

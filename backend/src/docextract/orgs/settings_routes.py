"""Organization settings (`/api/internal/org/settings`; Appendix D → Settings): processing — default
template, review mode, escalation, classification fallback and the templates auto-classification may pick
(D-035; read by the pipeline, `pipeline/engine.py`) — and the retention period (§8.3, D-033): files and
result data are purged `retention_days` after upload, 30 by default; self-hosted organizations may keep
documents forever (`null`); with billing the plan caps it (Free 7 days … Scale 180, §14.2) and automatic
classification needs a plan with `auto_classify`. Reading needs `org:read`, changing `org:update` (audited).

Stored in `organizations.settings`: `{"processing": {...}, "retention_days": 30 | null}`; an absent
`retention_days` means the default.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from docextract.audit.service import record
from docextract.auth.deps import OrgContext, app_settings, client_ip, require_permission
from docextract.auth.permissions import Permission
from docextract.billing.entitlements import entitlements
from docextract.config import Settings
from docextract.errors import APIError
from docextract.extractions.retention import (
    RETENTION_DEFAULT_DAYS,
    RETENTION_MAX_DAYS,
    configured_days,
    retention_days,
)
from docextract.orgs.models import Organization
from docextract.pipeline.engine import ProcessingOptions
from docextract.templates.service import AUTO, default_template_key, resolve_template

router = APIRouter(prefix="/org/settings", tags=["organizations"])

Reader = Annotated[OrgContext, Depends(require_permission(Permission.ORG_READ))]
Admin = Annotated[OrgContext, Depends(require_permission(Permission.ORG_UPDATE))]
AppSettings = Annotated[Settings, Depends(app_settings)]

MAX_CLASSIFY_TEMPLATES = 100

ReviewMode = Literal["auto", "always", "never"]
ClassifyFallback = Literal["default_template", "not_a_document"]


class ProcessingSettings(BaseModel):
    default_template: str = Field(description="Template key used when an upload names none, or `auto`.")
    review_mode: ReviewMode = Field(description="`auto`: review when validation asks; `always`; `never`.")
    escalation: bool = Field(description="Retry on the stronger `escalate` route when an error rule fails.")
    classify_fallback: ClassifyFallback = Field(
        description="`auto` uploads that match no template: use the default template, or fail `not_a_document`."
    )
    classify_templates: list[str] | None = Field(
        description="Template keys auto-classification may pick; null: every published template (D-035)."
    )


class RetentionSettings(BaseModel):
    days: int | None = Field(description="Days after upload before files and results are purged; null: never.")
    default_days: int = RETENTION_DEFAULT_DAYS
    max_days: int = RETENTION_MAX_DAYS
    allow_forever: bool = Field(description="Whether `days` may be null (self-hosted instances).")


class OrgSettingsOut(BaseModel):
    processing: ProcessingSettings
    retention: RetentionSettings


class ProcessingUpdate(BaseModel):
    default_template: str | None = Field(default=None, max_length=64)
    review_mode: ReviewMode | None = None
    escalation: bool | None = None
    classify_fallback: ClassifyFallback | None = None
    classify_templates: list[Annotated[str, Field(max_length=64)]] | None = Field(
        default=None, min_length=1, max_length=MAX_CLASSIFY_TEMPLATES, description="Send null for every template."
    )


class OrgSettingsIn(BaseModel):
    processing: ProcessingUpdate | None = None
    retention_days: int | None = Field(
        default=None, ge=1, le=RETENTION_MAX_DAYS, description="Send null to keep documents forever (self-host)."
    )


async def _read(session: AsyncSession, org: OrgContext, app: Settings) -> OrgSettingsOut:
    organization = await session.get(Organization, org.org_id)
    assert organization is not None
    stored = organization.settings or {}
    options = ProcessingOptions.from_settings(stored)
    cap = (await entitlements(session, app, org.org_id)).limit("retention_days")
    return OrgSettingsOut(
        processing=ProcessingSettings(
            default_template=await default_template_key(session, org.org_id),
            review_mode=options.review_mode,
            escalation=options.escalation,
            classify_fallback=options.classify_fallback,
            classify_templates=list(options.classify_templates) if options.classify_templates is not None else None,
        ),
        retention=RetentionSettings(
            days=retention_days(stored, cap),
            default_days=min(RETENTION_DEFAULT_DAYS, cap or RETENTION_DEFAULT_DAYS),
            max_days=cap or RETENTION_MAX_DAYS,
            allow_forever=app.deployment_mode == "selfhost" and not app.billing_enabled,
        ),
    )


async def _classify_templates(session: AsyncSession, keys: list[str] | None) -> list[str] | None:
    """The candidates auto-classification may pick: published templates only, without repeats."""
    if keys is None:
        return None
    unique = list(dict.fromkeys(keys))
    for key in unique:
        if key == AUTO or await resolve_template(session, key) is None:
            raise APIError(404, "template_not_found", f"No published template `{key}`.", field="classify_templates")
    return unique


@router.get("", operation_id="getOrgSettings")
async def get_org_settings(org: Reader, app: AppSettings) -> OrgSettingsOut:
    async with org.session() as session:
        return await _read(session, org, app)


@router.patch("", operation_id="updateOrgSettings")
async def update_org_settings(body: OrgSettingsIn, request: Request, org: Admin, app: AppSettings) -> OrgSettingsOut:
    changes: dict[str, Any] = {}
    async with org.session() as session:
        ent = await entitlements(session, app, org.org_id)
        organization = await session.get(Organization, org.org_id, with_for_update=True)
        assert organization is not None
        stored: dict[str, Any] = dict(organization.settings or {})
        if body.processing is not None:
            processing = dict(stored.get("processing") or {})
            update = body.processing.model_dump(exclude_unset=True, exclude_none=True)
            key = update.get("default_template")
            if key == AUTO or body.processing.classify_templates is not None:
                ent.require("auto_classify")
            if key is not None and key != AUTO and await resolve_template(session, key) is None:
                raise APIError(404, "template_not_found", f"No published template `{key}`.", field="default_template")
            update.pop("classify_templates", None)
            if "classify_templates" in body.processing.model_fields_set:
                update["classify_templates"] = await _classify_templates(session, body.processing.classify_templates)
            for name, value in update.items():
                if processing.get(name) != value:
                    processing[name] = changes[f"processing.{name}"] = value
            if "classify_templates" in processing and processing["classify_templates"] is None:
                del processing["classify_templates"]  # absent: every template
            stored["processing"] = processing
        if "retention_days" in body.model_fields_set:
            if body.retention_days is None and (app.deployment_mode != "selfhost" or app.billing_enabled):
                raise APIError(400, "invalid_request", "Choose a retention period in days.", field="retention_days")
            cap = ent.limit("retention_days")
            if body.retention_days is not None and cap is not None and body.retention_days > cap:
                raise APIError(
                    403,
                    "plan_limit_reached",
                    f"The {ent.plan_name} plan keeps documents at most {cap} days. Upgrade for longer retention.",
                    limit_name="retention_days",
                    limit=cap,
                    used=body.retention_days,
                    plan=ent.plan_key,
                )
            if configured_days(stored) != body.retention_days or "retention_days" not in stored:
                stored["retention_days"] = changes["retention_days"] = body.retention_days
        if changes:
            organization.settings = stored  # a new dict: JSONB columns are not mutation-tracked
            await session.flush()
            await record(
                session,
                "org.settings_updated",
                organization_id=org.org_id,
                actor_user_id=org.user_id,
                meta=changes,
                ip=client_ip(request),
            )
        return await _read(session, org, app)

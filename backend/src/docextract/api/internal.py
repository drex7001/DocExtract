"""Internal dashboard API (`/api/internal`). Excluded from the public spec; exported to
`openapi/internal.json` for the generated frontend client (D-008). Session-cookie auth; every
state-changing route requires the CSRF token (router-level dependency, inherited by sub-routers)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from docextract import __version__, edition
from docextract.admin import routes as admin_routes
from docextract.analytics import insights as analytics_insights
from docextract.analytics import routes as analytics_routes
from docextract.api import status as status_routes
from docextract.audit import routes as audit_routes
from docextract.auth import account_routes, api_key_routes, oidc_routes
from docextract.auth import routes as auth_routes
from docextract.auth.csrf import csrf_protect
from docextract.auth.oidc import configured_providers
from docextract.billing import internal_routes as billing_routes
from docextract.billing.service import BillingService
from docextract.edition import EE_FEATURES
from docextract.extractions import dashboard as document_routes
from docextract.llm import credential_routes as llm_key_routes
from docextract.llm.config import LLMStatus
from docextract.orgs import roles as org_roles
from docextract.orgs import routes as org_routes
from docextract.orgs import security_routes as org_security_routes
from docextract.orgs import settings_routes as org_settings_routes
from docextract.plugins import Edition, PluginRegistry
from docextract.storage import settings_routes as storage_settings_routes
from docextract.templates import authoring_routes as template_authoring_routes
from docextract.templates import internal_routes as template_routes
from docextract.webhooks import routes as webhook_routes

INTERNAL_PREFIX = "/api/internal"

router = APIRouter(prefix=INTERNAL_PREFIX, tags=["internal"], dependencies=[Depends(csrf_protect)])


def plugin_router() -> APIRouter:
    """A fresh `/api/internal` router (session + CSRF like core's) for the routes plugins contribute."""
    return APIRouter(prefix=INTERNAL_PREFIX, tags=["internal"], dependencies=[Depends(csrf_protect)])


class OIDCProviderInfo(BaseModel):
    id: str
    name: str


class LLMInfo(BaseModel):
    fake: bool = Field(description="Documents are answered by the Fake provider: no LLM provider is configured.")
    escalate: bool = Field(description="An `escalate` route is configured (re-runs may use it).")


class BillingInfo(BaseModel):
    enabled: bool = Field(description="Plans, credits and the Billing page apply on this instance.")
    provider: str | None = Field(description="`paddle`, or `fake` in development.")


class MetaResponse(BaseModel):
    """Instance facts the SPA needs before login (edition badge, banners, sign-in buttons)."""

    name: Literal["DocExtract"] = "DocExtract"
    version: str
    edition: Edition
    deployment_mode: Literal["selfhost", "cloud"]
    plugins: list[str]
    oidc_providers: list[OIDCProviderInfo]
    llm: LLMInfo
    billing: BillingInfo
    ee_features: list[Literal["sso", "scim", "audit_export", "custom_roles"]] = Field(
        description="Enterprise features this instance provides (cloud mode, or a self-hosted licence); plans may "
        "still limit them per organization."
    )


@router.get("/meta", operation_id="getMeta")
async def get_meta(request: Request) -> MetaResponse:
    registry: PluginRegistry = request.app.state.plugins
    status: LLMStatus = request.app.state.llm_status
    billing: BillingService = request.app.state.billing
    info = edition.current()
    return MetaResponse(
        version=__version__,
        edition=info.edition(),
        deployment_mode=registry.settings.deployment_mode,
        plugins=registry.loaded,
        oidc_providers=[
            OIDCProviderInfo(id=provider.id, name=provider.name)
            for provider in configured_providers(registry.settings).values()
        ],
        llm=LLMInfo(fake=status.fake, escalate=status.escalate),
        billing=BillingInfo(enabled=billing.enabled, provider=billing.provider.name if billing.provider else None),
        ee_features=[feature for feature in EE_FEATURES if feature in info.ee_features()],  # type: ignore[misc]
    )


router.include_router(status_routes.router)
router.include_router(auth_routes.router)
router.include_router(oidc_routes.router)
router.include_router(account_routes.router)
router.include_router(org_routes.router)
router.include_router(api_key_routes.router)
router.include_router(audit_routes.router)
router.include_router(webhook_routes.router)
router.include_router(org_settings_routes.router)
router.include_router(org_security_routes.router)
router.include_router(org_roles.router)
router.include_router(storage_settings_routes.router)
router.include_router(llm_key_routes.router)
router.include_router(analytics_routes.router)
router.include_router(analytics_insights.router)
router.include_router(billing_routes.router)
router.include_router(admin_routes.router)
router.include_router(template_routes.router)
router.include_router(template_authoring_routes.router)
router.include_router(document_routes.router)

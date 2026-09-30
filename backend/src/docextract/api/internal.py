"""Internal dashboard API (`/api/internal`). Excluded from the public spec; exported to
`openapi/internal.json` for the generated frontend client (D-008). Session-cookie auth; every
state-changing route requires the CSRF token (router-level dependency, inherited by sub-routers)."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from docextract import __version__
from docextract.audit import routes as audit_routes
from docextract.auth import account_routes, api_key_routes, oidc_routes
from docextract.auth import routes as auth_routes
from docextract.auth.csrf import csrf_protect
from docextract.auth.oidc import configured_providers
from docextract.orgs import routes as org_routes
from docextract.plugins import Edition, PluginRegistry
from docextract.webhooks import routes as webhook_routes

INTERNAL_PREFIX = "/api/internal"

router = APIRouter(prefix=INTERNAL_PREFIX, tags=["internal"], dependencies=[Depends(csrf_protect)])


class OIDCProviderInfo(BaseModel):
    id: str
    name: str


class MetaResponse(BaseModel):
    """Instance facts the SPA needs before login (edition badge, banners, sign-in buttons)."""

    name: Literal["DocExtract"] = "DocExtract"
    version: str
    edition: Edition
    deployment_mode: Literal["selfhost", "cloud"]
    plugins: list[str]
    oidc_providers: list[OIDCProviderInfo]


@router.get("/meta", operation_id="getMeta")
async def get_meta(request: Request) -> MetaResponse:
    registry: PluginRegistry = request.app.state.plugins
    return MetaResponse(
        version=__version__,
        edition=registry.edition,
        deployment_mode=registry.settings.deployment_mode,
        plugins=registry.loaded,
        oidc_providers=[
            OIDCProviderInfo(id=provider.id, name=provider.name)
            for provider in configured_providers(registry.settings).values()
        ],
    )


router.include_router(auth_routes.router)
router.include_router(oidc_routes.router)
router.include_router(account_routes.router)
router.include_router(org_routes.router)
router.include_router(api_key_routes.router)
router.include_router(audit_routes.router)
router.include_router(webhook_routes.router)

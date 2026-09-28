"""Internal dashboard API (`/api/internal`). Excluded from the public spec; exported to
`openapi/internal.json` for the generated frontend client (D-008). Session auth + CSRF arrive in M2."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel

from docextract import __version__
from docextract.plugins import Edition, PluginRegistry

INTERNAL_PREFIX = "/api/internal"

router = APIRouter(prefix=INTERNAL_PREFIX, tags=["internal"])


class MetaResponse(BaseModel):
    """Instance facts the SPA needs before login (edition badge, banners)."""

    name: Literal["DocExtract"] = "DocExtract"
    version: str
    edition: Edition
    deployment_mode: Literal["selfhost", "cloud"]
    plugins: list[str]


@router.get("/meta", operation_id="getMeta")
async def get_meta(request: Request) -> MetaResponse:
    registry: PluginRegistry = request.app.state.plugins
    return MetaResponse(
        version=__version__,
        edition=registry.edition,
        deployment_mode=registry.settings.deployment_mode,
        plugins=registry.loaded,
    )

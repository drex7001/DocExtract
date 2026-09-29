"""Public API (`/v1`, ARCHITECTURE.md §9). API-key authentication, per-organization rate limits
(`docextract.api.limits`); the committed contract is `openapi/public.json`."""

from __future__ import annotations

from fastapi import APIRouter

from docextract.billing import routes as usage_routes
from docextract.extractions import routes as extraction_routes
from docextract.templates import routes as template_routes

PUBLIC_PREFIX = "/v1"

router = APIRouter(prefix=PUBLIC_PREFIX)
router.include_router(extraction_routes.router)
router.include_router(template_routes.router)
router.include_router(usage_routes.router)

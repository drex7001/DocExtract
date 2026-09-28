"""OpenAPI documents: the public contract (`/v1` only) and the internal spec the dashboard client is
generated from (D-008). Exported to `openapi/*.json` by `openapi_export`, served at runtime as
`/v1/openapi.json` for the Scalar reference at `/docs` (internal routes are never published)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import RouteContext, iter_route_contexts

from docextract.api.internal import INTERNAL_PREFIX
from docextract.api.v1 import PUBLIC_PREFIX

# API contract version (path-versioned, ARCHITECTURE.md §9), not the package version.
PUBLIC_API_VERSION = "1"

PUBLIC_DESCRIPTION = """Turn business documents into validated JSON that matches a template you control.

Authenticate with an API key from the dashboard: `Authorization: Bearer dx_live_…` (test keys, `dx_test_…`,
are processed normally, never billed and capped at 50 pages per day). Errors use one envelope:
`{"error": {"code", "message", "request_id"}}`; every response carries `X-Request-Id`.

Upload with `POST /v1/extractions`, then poll `GET /v1/extractions/{id}` (it returns `Retry-After` while the
extraction is running) or receive a webhook. Money in `data` is exact: JSON numbers exactly as printed on the
document (`12.50` stays `12.50`) — parse them as decimals, not floats.

Rate limits per organization (per minute): 120 requests, 30 uploads, and a separate 600 for
`GET /v1/extractions/{id}`. Every response reports `RateLimit-Limit`, `RateLimit-Remaining` and
`RateLimit-Reset`; a `429` carries `Retry-After`."""

_ERROR_ENVELOPE_REF = "#/components/schemas/ErrorEnvelope"


def _routes(app: FastAPI, *prefixes: str) -> list[RouteContext]:
    # FastAPI >= 0.14x keeps included routers nested; iter_route_contexts flattens them.
    return [
        route
        for route in iter_route_contexts(app.routes)
        if route.include_in_schema and (route.path or "").startswith(prefixes)
    ]


def _as_public_contract(spec: dict[str, Any]) -> dict[str, Any]:
    """Bearer auth for every operation, and no FastAPI default 422s: request validation errors are
    400 `invalid_request` here (D-019); 422 means `too_many_pages` only."""
    components = spec.setdefault("components", {})
    components.setdefault("securitySchemes", {})["apiKey"] = {
        "type": "http",
        "scheme": "bearer",
        "description": "An API key: `dx_live_…` or `dx_test_…`.",
    }
    spec["security"] = [{"apiKey": []}]
    for path_item in spec.get("paths", {}).values():
        for operation in path_item.values():
            responses = operation.get("responses", {})
            default_422 = responses.get("422", {}).get("content", {}).get("application/json", {}).get("schema", {})
            if default_422.get("$ref", "").endswith("/HTTPValidationError"):
                del responses["422"]
                responses.setdefault(
                    "400",
                    {
                        "description": "`invalid_request`",
                        "content": {"application/json": {"schema": {"$ref": _ERROR_ENVELOPE_REF}}},
                    },
                )
    schemas = components.get("schemas", {})
    for unused in ("HTTPValidationError", "ValidationError"):
        if unused in schemas and f'/{unused}"' not in json.dumps(spec["paths"]):
            del schemas[unused]
    return spec


def public_spec(app: FastAPI) -> dict[str, Any]:
    spec = get_openapi(
        title="DocExtract API",
        version=PUBLIC_API_VERSION,
        description=PUBLIC_DESCRIPTION,
        routes=_routes(app, PUBLIC_PREFIX),
    )
    return _as_public_contract(spec)


def internal_spec(app: FastAPI) -> dict[str, Any]:
    return get_openapi(
        title="DocExtract internal dashboard API",
        version=PUBLIC_API_VERSION,
        description="Internal API used by the DocExtract dashboard. Not a public contract.",
        routes=_routes(app, PUBLIC_PREFIX, INTERNAL_PREFIX),
    )

"""Export the OpenAPI specs: `openapi/public.json` (public `/v1` API only — the committed contract,
diffed in CI) and `openapi/internal.json` (everything the dashboard calls; source of the generated
frontend client, D-008).

Usage: `python -m docextract.openapi_export [OUT_DIR]` (default: <repo>/openapi).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import RouteContext, iter_route_contexts
from pydantic import SecretStr

from docextract.api.internal import INTERNAL_PREFIX
from docextract.api.v1 import PUBLIC_PREFIX
from docextract.app import create_app
from docextract.config import Settings

# API contract version (path-versioned, ARCHITECTURE.md §9), not the package version.
PUBLIC_API_VERSION = "1"
_REPO_DIR = Path(__file__).resolve().parents[3]


def _routes(app: FastAPI, *prefixes: str) -> list[RouteContext]:
    # FastAPI >= 0.14x keeps included routers nested; iter_route_contexts flattens them.
    return [
        route
        for route in iter_route_contexts(app.routes)
        if route.include_in_schema and (route.path or "").startswith(prefixes)
    ]


def public_spec(app: FastAPI) -> dict[str, Any]:
    return get_openapi(
        title="DocExtract API",
        version=PUBLIC_API_VERSION,
        description="Public REST API. Authenticate with an API key: `Authorization: Bearer dx_live_...`.",
        routes=_routes(app, PUBLIC_PREFIX),
    )


def internal_spec(app: FastAPI) -> dict[str, Any]:
    return get_openapi(
        title="DocExtract internal dashboard API",
        version=PUBLIC_API_VERSION,
        description="Internal API used by the DocExtract dashboard. Not a public contract.",
        routes=_routes(app, PUBLIC_PREFIX, INTERNAL_PREFIX),
    )


def _export_app() -> FastAPI:
    # Spec generation needs no database or secrets; placeholder settings keep it hermetic.
    settings = Settings(
        database_url="postgresql+asyncpg://openapi@localhost/openapi",
        secret_key=SecretStr("openapi-export-placeholder-secret-key"),
        encryption_master_key=SecretStr("openapi-export-placeholder-master-key"),
        log_level="WARNING",
    )
    return create_app(settings)


def write_specs(out_dir: Path) -> list[Path]:
    app = _export_app()
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, spec in (("public.json", public_spec(app)), ("internal.json", internal_spec(app))):
        path = out_dir / name
        path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    out_dir = Path(args[0]) if args else _REPO_DIR / "openapi"
    for path in write_specs(out_dir):
        print(f"wrote {path}")


if __name__ == "__main__":  # pragma: no cover
    main()

"""API reference (ARCHITECTURE.md §9): Scalar at `/docs`, rendered from the public spec only
(`/v1/openapi.json`; internal routes are never published). The Scalar bundle is vendored into the
package (D-014, `scripts/vendor-scalar.sh`), so the page loads nothing from third parties and runs
under the same strict CSP as the SPA (`script-src 'self'`, `connect-src 'self'`). None of these
routes are part of either spec.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from starlette.responses import FileResponse, Response

from docextract.api.spec import public_spec
from docextract.responses import DecimalJSONResponse

router = APIRouter(include_in_schema=False)

SCALAR_DIR = Path(__file__).resolve().parents[1] / "static" / "scalar"
SCALAR_VERSION = (SCALAR_DIR / "VERSION").read_text().split()[1] if (SCALAR_DIR / "VERSION").is_file() else "0"

_PAGE = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>DocExtract API reference</title>
  </head>
  <body>
    <div id="api-reference"></div>
    <script src="/docs/scalar.js?v={SCALAR_VERSION}"></script>
    <script src="/docs/init.js?v={SCALAR_VERSION}"></script>
  </body>
</html>
"""

# External script (not inline) so the page keeps `script-src 'self'`. No default fonts, no hosted
# API client, requests only to this origin.
_INIT = """Scalar.createApiReference("#api-reference", {
  url: "/v1/openapi.json",
  withDefaultFonts: false,
  hideClientButton: true,
  servers: [{ url: window.location.origin, description: "This instance" }],
});
"""

_IMMUTABLE = "public, max-age=31536000, immutable"


@router.get("/docs")
async def docs_page() -> Response:
    return Response(_PAGE, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@router.get("/docs/scalar.js")
async def scalar_bundle() -> Response:
    return FileResponse(
        SCALAR_DIR / "standalone.js", media_type="text/javascript; charset=utf-8", headers={"Cache-Control": _IMMUTABLE}
    )


@router.get("/docs/init.js")
async def scalar_init() -> Response:
    return Response(_INIT, media_type="text/javascript; charset=utf-8", headers={"Cache-Control": _IMMUTABLE})


@router.get("/v1/openapi.json")
async def openapi_document(request: Request) -> Response:
    spec: dict[str, Any] | None = getattr(request.app.state, "public_spec", None)
    if spec is None:
        spec = public_spec(request.app)
        request.app.state.public_spec = spec
    return DecimalJSONResponse(spec, headers={"Cache-Control": "no-cache"})

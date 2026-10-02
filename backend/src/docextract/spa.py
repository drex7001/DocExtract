"""Serves the built React SPA in production mode (ARCHITECTURE.md §2: one Python service).

Installed as the router's *default* handler, so it only sees requests no route matched: real routes
keep their 405s, API prefixes keep JSON 404s, and every other GET gets a file or `index.html`.
"""

from __future__ import annotations

from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import FileResponse
from starlette.types import Receive, Scope, Send

from docextract.api.v1 import PUBLIC_PREFIX

# Paths that belong to the backend; unknown paths under them are JSON 404s, never the SPA.
_BACKEND_PREFIXES = (PUBLIC_PREFIX, "/api", "/files", "/docs", "/billing", "/saml", "/scim", "/healthz", "/readyz")
_IMMUTABLE = "public, max-age=31536000, immutable"  # Vite emits content-hashed files in assets/


def _is_backend_path(path: str) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in _BACKEND_PREFIXES)


class SPAFallback:
    def __init__(self, dist_dir: Path | None) -> None:
        self.dist_dir = dist_dir.resolve() if dist_dir is not None else None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        path: str = scope["path"]
        if self.dist_dir is None or scope["method"] not in ("GET", "HEAD") or _is_backend_path(path):
            raise HTTPException(status_code=404)

        relative = path.lstrip("/")
        candidate = (self.dist_dir / relative).resolve()
        if relative and candidate.is_file() and candidate.is_relative_to(self.dist_dir):
            cache = _IMMUTABLE if candidate.parent.name == "assets" else "no-cache"
            response = FileResponse(candidate, headers={"Cache-Control": cache})
        elif "." in Path(relative).name:
            raise HTTPException(status_code=404)  # a missing asset, not a client-side route
        else:
            response = FileResponse(self.dist_dir / "index.html", headers={"Cache-Control": "no-cache"})
        await response(scope, receive, send)

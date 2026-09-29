"""`GET /files/<token>`: signed downloads for the `file://` backend (ARCHITECTURE.md §8.2) — the same
contract as an S3/GCS/Azure presigned URL. Not part of either OpenAPI spec.

The token is the only credential. Invalid or expired tokens are 404 and count against the per-IP
limit for unauthenticated requests. Files are sandboxed by CSP and carry the disposition stored
with the object (`attachment` for originals, §17).
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from starlette.responses import FileResponse, Response

from docextract.auth.deps import client_ip, rate_limited
from docextract.errors import APIError
from docextract.ratelimit import RateLimiter
from docextract.security.tokens import BadSignatureError
from docextract.storage.base import InvalidKeyError
from docextract.storage.local_store import FILES_ROUTE, LocalBlobStore

router = APIRouter(include_in_schema=False)

_NOT_FOUND = "This link is invalid or has expired."


@router.get(FILES_ROUTE + "/{token}")
async def get_file(token: str, request: Request) -> Response:
    store = request.app.state.blob_store
    if not isinstance(store, LocalBlobStore):
        raise APIError(404, "not_found", _NOT_FOUND)  # object stores serve their own presigned URLs
    try:
        key = store.key_from_token(token)
    except (BadSignatureError, InvalidKeyError):
        limiter: RateLimiter = request.app.state.rate_limiter
        result = await limiter.hit(f"ip:files:{client_ip(request) or 'unknown'}", limit=20, window_s=60)
        if not result.allowed:
            raise rate_limited(result) from None
        raise APIError(404, "not_found", _NOT_FOUND) from None
    path = store.path_for(key)
    if not path.is_file():
        raise APIError(404, "not_found", _NOT_FOUND)
    attributes = await store.attributes(key)
    headers = {
        "Cache-Control": "private, max-age=300",
        # Never let a stored file act as a page of this origin.
        "Content-Security-Policy": "default-src 'none'; sandbox",
    }
    if attributes.content_disposition:
        headers["Content-Disposition"] = attributes.content_disposition
    return FileResponse(path, media_type=attributes.content_type, headers=headers)

"""`GET /files/<token>`: signed downloads for the `file://` backend (ARCHITECTURE.md §8.2) — the same
contract as an S3/GCS/Azure presigned URL — and `GET /files/byo/<token>`: objects in an organization's own bucket
(§8.3, M10), streamed through the app so the customer's bucket stays private and our CSP unchanged. Not part of
either OpenAPI spec.

The token is the only credential. Invalid or expired tokens are 404 and count against the per-IP
limit for unauthenticated requests. Files are sandboxed by CSP and carry the disposition stored
with the object (`attachment` for originals, §17).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Request
from starlette.responses import FileResponse, Response, StreamingResponse

from docextract.auth.deps import client_ip, rate_limited
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.ratelimit import RateLimiter
from docextract.security.tokens import BadSignatureError
from docextract.storage.base import BlobNotFoundError, InvalidKeyError, StorageUnavailableError, validate_key
from docextract.storage.byo import BYO_FILES_ROUTE, StoreResolver, stream_first
from docextract.storage.local_store import FILES_ROUTE, LocalBlobStore

router = APIRouter(include_in_schema=False)

_NOT_FOUND = "This link is invalid or has expired."


_HEADERS = {
    "Cache-Control": "private, max-age=300",
    # Never let a stored file act as a page of this origin.
    "Content-Security-Policy": "default-src 'none'; sandbox",
}


async def _bad_token(request: Request) -> APIError:
    limiter: RateLimiter = request.app.state.rate_limiter
    result = await limiter.hit(f"ip:files:{client_ip(request) or 'unknown'}", limit=20, window_s=60)
    if not result.allowed:
        return rate_limited(result)
    return APIError(404, "not_found", _NOT_FOUND)


@router.get(BYO_FILES_ROUTE + "/{token}")
async def get_byo_file(token: str, request: Request) -> Response:
    stores: StoreResolver = request.app.state.stores
    try:
        claims = stores.read_token(token)
        key = validate_key(str(claims["k"]))
        org_id, config_id = uuid.UUID(str(claims["o"])), uuid.UUID(str(claims["c"]))
        content_type = str(claims["t"])
    except (BadSignatureError, InvalidKeyError, KeyError, ValueError):
        raise await _bad_token(request) from None
    try:
        async with tenant_session(request.app.state.db, org_id) as session:
            store = await stores.get(session, config_id)
        body = await stream_first(store.get_stream(key))
    except BlobNotFoundError:
        raise APIError(404, "not_found", _NOT_FOUND) from None
    except StorageUnavailableError:
        raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None
    headers = dict(_HEADERS)
    if claims.get("d"):
        headers["Content-Disposition"] = str(claims["d"])
    return StreamingResponse(body, media_type=content_type, headers=headers)


@router.get(FILES_ROUTE + "/{token}")
async def get_file(token: str, request: Request) -> Response:
    store = request.app.state.blob_store
    if not isinstance(store, LocalBlobStore):
        raise APIError(404, "not_found", _NOT_FOUND)  # object stores serve their own presigned URLs
    try:
        key = store.key_from_token(token)
    except (BadSignatureError, InvalidKeyError):
        raise await _bad_token(request) from None
    path = store.path_for(key)
    if not path.is_file():
        raise APIError(404, "not_found", _NOT_FOUND)
    attributes = await store.attributes(key)
    headers = dict(_HEADERS)
    if attributes.content_disposition:
        headers["Content-Disposition"] = attributes.content_disposition
    return FileResponse(path, media_type=attributes.content_type, headers=headers)

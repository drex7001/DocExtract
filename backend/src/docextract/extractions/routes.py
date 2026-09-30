"""`/v1/extractions` (ARCHITECTURE.md §9, Appendix A). API-key auth with scopes; the organization
always comes from the key, and another organization's extraction is a plain 404 (§6.3)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from docextract import clock, jsonutil
from docextract.analytics import rollups
from docextract.audit.service import record
from docextract.auth.api_keys import ApiKeyContext, require_scope
from docextract.auth.deps import client_ip
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.errors import APIError
from docextract.extractions import service
from docextract.extractions.models import Extraction, ExtractionResult
from docextract.extractions.representation import poll_headers, public_id, represent
from docextract.extractions.schemas import Extraction as ExtractionOut
from docextract.extractions.schemas import (
    ExtractionCreated,
    ExtractionDeleted,
    ExtractionList,
    Status,
    error_responses,
)
from docextract.extractions.upload import MAX_METADATA_BYTES, create_from_upload
from docextract.ids import InvalidPublicIdError, decode_public_id
from docextract.logs import get_logger
from docextract.responses import DecimalJSONResponse
from docextract.storage.base import BlobStore, StorageUnavailableError
from docextract.storage.keys import extraction_prefix, page_image_key
from docextract.templates.validation import conform, normalize, validate
from docextract.webhooks import service as webhooks

router = APIRouter(prefix="/extractions", tags=["Extractions"])
log = get_logger("docextract.extractions")

UploadKey = Annotated[ApiKeyContext, Depends(require_scope("extractions:write", bucket="upload"))]
WriteKey = Annotated[ApiKeyContext, Depends(require_scope("extractions:write"))]
ReadKey = Annotated[ApiKeyContext, Depends(require_scope("extractions:read"))]
PollKey = Annotated[ApiKeyContext, Depends(require_scope("extractions:read", bucket="poll"))]
ExtractionId = Annotated[str, Path(description="Extraction id (`ext_…`).")]

_NOT_FOUND = "Extraction not found."
PAGE_URL_TTL_S = 300  # signed page-image URLs: five minutes
_UPLOAD_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {
                            "type": "string",
                            "format": "binary",
                            "description": "PDF, JPEG, PNG, WEBP or HEIC; at most 20 MB and 10 pages. "
                            "The type is detected from the content, not the file name.",
                        },
                        "template": {
                            "type": "string",
                            "description": "Template key, or `auto` to classify. Default: the organization's "
                            "default template (initially `invoice`).",
                        },
                        "template_version": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Pin a published template version (requires `template`).",
                        },
                        "metadata": {
                            "type": "string",
                            "description": f"A JSON object (at most {MAX_METADATA_BYTES} bytes) returned with "
                            "the result and in webhooks.",
                        },
                        "webhook_url": {
                            "type": "string",
                            "description": "https URL that receives this extraction's events instead of the "
                            "default webhook endpoint, signed with its secret. Needs a default endpoint.",
                        },
                    },
                }
            }
        },
    },
    "parameters": [
        {
            "name": "Idempotency-Key",
            "in": "header",
            "required": False,
            "schema": {"type": "string", "maxLength": 255},
            "description": "Retry-safe uploads: the same key and file within 24 h returns the original "
            "response; the same key with a different file is 409 `idempotency_conflict`.",
        }
    ],
}
_APPROVE_OPENAPI: dict[str, Any] = {
    "requestBody": {
        "required": False,
        "content": {
            "application/json": {
                "schema": {
                    "type": "object",
                    "properties": {
                        "data": {
                            "type": "object",
                            "description": "Corrected data in the template's shape; validated before approval.",
                        }
                    },
                    "additionalProperties": False,
                }
            }
        },
    }
}


def _db(request: Request) -> Database:
    db: Database = request.app.state.db
    return db


def _uuid(extraction_id: str) -> uuid.UUID:
    try:
        return decode_public_id("ext", extraction_id)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", _NOT_FOUND) from None


async def _load(session: AsyncSession, extraction_id: str, *, for_update: bool = False) -> Extraction:
    query = select(Extraction).where(Extraction.id == _uuid(extraction_id), Extraction.deleted_at.is_(None))
    extraction = (await session.execute(query.with_for_update() if for_update else query)).scalar_one_or_none()
    if extraction is None:
        raise APIError(404, "not_found", _NOT_FOUND)
    return extraction


async def _represent_one(session: AsyncSession, extraction: Extraction) -> dict[str, Any]:
    results = await service.current_results(session, [extraction.id])
    versions = await service.template_versions(
        session, {extraction.template_version_id} if extraction.template_version_id else set()
    )
    current = results.get(extraction.id)
    return represent(
        extraction,
        versions.get(extraction.template_version_id) if extraction.template_version_id else None,
        current.result if current else None,
        current.machine if current else None,
    )


@router.post(
    "",
    status_code=202,
    response_model=ExtractionCreated,
    responses=error_responses(400, 401, 402, 403, 404, 409, 413, 415, 422, 429, 503),
    openapi_extra=_UPLOAD_OPENAPI,
    operation_id="createExtraction",
    summary="Upload a document",
)
async def create_extraction(request: Request, api_key: UploadKey) -> Response:
    """Upload a document as `multipart/form-data`. Returns `202` with the extraction id; poll
    `GET /v1/extractions/{id}` (or use a webhook) for the result."""
    return await create_from_upload(request, api_key)


@router.get(
    "",
    response_model=ExtractionList,
    responses=error_responses(400, 401, 403, 429),
    operation_id="listExtractions",
    summary="List extractions",
)
async def list_extractions(
    request: Request,
    api_key: ReadKey,
    status: Annotated[Status | None, Query(description="Only extractions in this status.")] = None,
    template: Annotated[str | None, Query(max_length=64, description="Only this template key.")] = None,
    created_after: Annotated[datetime | None, Query(description="ISO 8601; inclusive.")] = None,
    created_before: Annotated[datetime | None, Query(description="ISO 8601; exclusive.")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(description="`next_cursor` of the previous page.")] = None,
) -> Response:
    """Newest first, cursor-paginated."""
    query = select(Extraction).where(Extraction.deleted_at.is_(None))
    if cursor is not None:
        try:
            query = query.where(Extraction.id < decode_public_id("ext", cursor))
        except InvalidPublicIdError:
            raise APIError(400, "invalid_request", "`cursor` is not a valid cursor.") from None
    if status is not None:
        query = query.where(Extraction.status == status)
    if template is not None:
        query = query.where(Extraction.template_key == template)
    if created_after is not None:
        query = query.where(Extraction.created_at >= created_after)
    if created_before is not None:
        query = query.where(Extraction.created_at < created_before)
    async with tenant_session(_db(request), api_key.org_id) as session:
        rows = list((await session.execute(query.order_by(Extraction.id.desc()).limit(limit + 1))).scalars())
        page = rows[:limit]
        results = await service.current_results(session, [row.id for row in page])
        versions = await service.template_versions(
            session, {row.template_version_id for row in page if row.template_version_id}
        )
    items = []
    for row in page:
        current = results.get(row.id)
        resolved = versions.get(row.template_version_id) if row.template_version_id else None
        items.append(
            represent(row, resolved, current.result if current else None, current.machine if current else None)
        )
    has_more = len(rows) > limit
    return DecimalJSONResponse(
        {"data": items, "has_more": has_more, "next_cursor": public_id(page[-1]) if has_more else None}
    )


@router.get(
    "/{extraction_id}",
    response_model=ExtractionOut,
    responses=error_responses(401, 403, 404, 429),
    operation_id="getExtraction",
    summary="Get an extraction",
)
async def get_extraction(extraction_id: ExtractionId, request: Request, api_key: PollKey) -> Response:
    """Status and result. While `queued` or `processing` the response carries `Retry-After: 3`."""
    async with tenant_session(_db(request), api_key.org_id) as session:
        extraction = await _load(session, extraction_id)
        body = await _represent_one(session, extraction)
    return DecimalJSONResponse(body, headers=poll_headers(extraction))


def _approval_data(raw: bytes) -> dict[str, Any] | None:
    if not raw.strip():
        return None
    try:
        body = jsonutil.loads(raw)
    except ValueError:
        raise APIError(400, "invalid_request", "The request body must be JSON.") from None
    if not isinstance(body, dict) or set(body) - {"data"}:
        raise APIError(400, "invalid_request", 'The body must be an object with an optional "data" field.')
    data = body.get("data")
    if data is not None and not isinstance(data, dict):
        raise APIError(400, "invalid_request", "`data` must be a JSON object.")
    return data


@router.post(
    "/{extraction_id}/approve",
    response_model=ExtractionOut,
    responses=error_responses(400, 401, 403, 404, 429),
    openapi_extra=_APPROVE_OPENAPI,
    operation_id="approveExtraction",
    summary="Approve an extraction",
)
async def approve_extraction(extraction_id: ExtractionId, request: Request, api_key: WriteKey) -> Response:
    """Approve a `completed` or `needs_review` extraction, optionally with corrected `data`, which is
    checked against the template and stored as the corrected result. Approving again without data
    is a no-op."""
    data = _approval_data(await request.body())
    now = clock.utcnow()
    async with tenant_session(_db(request), api_key.org_id) as session:
        extraction = await _load(session, extraction_id, for_update=True)
        if extraction.status == "approved" and data is None:
            return DecimalJSONResponse(await _represent_one(session, extraction))
        if extraction.status not in ("completed", "needs_review"):
            raise APIError(
                400,
                "invalid_request",
                f"Only completed or needs_review extractions can be approved (this one is {extraction.status}).",
                status=extraction.status,
            )
        if data is not None:
            versions = await service.template_versions(
                session, {extraction.template_version_id} if extraction.template_version_id else set()
            )
            template = versions.get(extraction.template_version_id) if extraction.template_version_id else None
            if template is None:
                raise APIError(400, "invalid_request", "This extraction has no template to validate data against.")
            definition = template.parsed()
            problems = conform(definition, data)
            if problems:
                raise APIError(400, "invalid_request", "`data` does not match the template.", details=problems)
            normalized = normalize(definition, data)
            current = (await service.current_results(session, [extraction.id])).get(extraction.id)
            baseline = current.machine.data if current and current.machine else None
            await rollups.record_corrected_fields(
                session,
                org_id=api_key.org_id,
                template_version_id=template.version_id,
                day=now.date(),
                paths=rollups.corrected_paths(definition, baseline, normalized),
            )
            session.add(
                ExtractionResult(
                    organization_id=api_key.org_id,
                    extraction_id=extraction.id,
                    kind="corrected",
                    data=normalized,
                    validation=validate(definition, normalized).as_json(),
                    created_at=now,
                )
            )
        extraction.status = "approved"
        extraction.approved_at = now
        await webhooks.enqueue_extraction_event(
            session, request.app.state.job_queue, extraction=extraction, event="extraction.approved", now=now
        )
        await record(
            session,
            "extraction.approved",
            organization_id=api_key.org_id,
            actor_api_key_id=api_key.key_id,
            subject=public_id(extraction),
            meta={"corrected": data is not None},
            ip=client_ip(request),
        )
        await session.flush()
        body = await _represent_one(session, extraction)
    return DecimalJSONResponse(body)


@router.delete(
    "/{extraction_id}",
    response_model=ExtractionDeleted,
    responses=error_responses(401, 403, 404, 429, 503),
    operation_id="deleteExtraction",
    summary="Delete an extraction",
)
async def delete_extraction(extraction_id: ExtractionId, request: Request, api_key: WriteKey) -> Response:
    """Delete the stored files and results now. The extraction then no longer exists for the API."""
    store: BlobStore = request.app.state.blob_store
    async with tenant_session(_db(request), api_key.org_id) as session:
        extraction = await _load(session, extraction_id)
    try:
        await store.delete_prefix(extraction_prefix(api_key.org_id, extraction.id))
    except StorageUnavailableError as exc:
        log.error("delete_storage_unavailable", error=str(exc))
        raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None
    async with tenant_session(_db(request), api_key.org_id) as session:
        extraction = await _load(session, extraction_id, for_update=True)
        await service.tombstone(session, extraction, clock.utcnow())
        await record(
            session,
            "extraction.deleted",
            organization_id=api_key.org_id,
            actor_api_key_id=api_key.key_id,
            subject=public_id(extraction),
            ip=client_ip(request),
        )
    return DecimalJSONResponse({"id": public_id(extraction), "deleted": True})


@router.get(
    "/{extraction_id}/pages/{page}",
    status_code=302,
    responses={
        **error_responses(401, 403, 404, 429, 503),
        302: {"description": "Redirect to a short-lived signed URL of the page image (JPEG)."},
    },
    operation_id="getExtractionPage",
    summary="Get a page image",
)
async def get_page(
    extraction_id: ExtractionId,
    page: Annotated[int, Path(ge=1, le=10, description="Page number, from 1.")],
    request: Request,
    api_key: ReadKey,
) -> Response:
    """Redirects to a short-lived URL of the rendered page image (JPEG, long edge at most 2,000 px).
    Pages exist once the processing pipeline has rendered them; before that, and for pages beyond the
    document, this is 404."""
    async with tenant_session(_db(request), api_key.org_id) as session:
        extraction = await _load(session, extraction_id)
    if page > extraction.rendered_pages:
        raise APIError(404, "not_found", "No page image is available for this page (yet).")
    store: BlobStore = request.app.state.blob_store
    try:
        url = await store.signed_get_url(page_image_key(api_key.org_id, extraction.id, page), PAGE_URL_TTL_S)
    except StorageUnavailableError as exc:
        log.error("page_url_storage_unavailable", error=str(exc))
        raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None
    return Response(status_code=302, headers={"Location": url, "Cache-Control": "private, max-age=60"})

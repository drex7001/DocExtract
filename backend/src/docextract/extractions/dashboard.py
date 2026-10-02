"""The dashboard's documents API (`/api/internal/extractions`, `/api/internal/validate`; Appendix D).

Session auth with the organization in `X-DocExtract-Org`; `documents:work` for everything except delete
(`documents:delete`). The same actions as `/v1` (`extractions/actions.py`), plus what only people do:
saving a correction without approving, validating edits as they are typed, re-running, exporting.

Money (D-017): `data`, `validation`, `metadata`, classification and the template definition carry every
decimal as a string — see `extractions/wire.py`; corrections come back the same way.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask
from starlette.responses import FileResponse, Response, StreamingResponse

from docextract import clock
from docextract.analytics.rollups import corrected_paths
from docextract.api.limits import enforce_org_limits
from docextract.audit.models import AuditLogEntry
from docextract.audit.service import record
from docextract.auth.deps import OrgContext, client_ip, require_permission
from docextract.auth.models import ApiKey
from docextract.auth.permissions import Permission
from docextract.auth.schemas import Done
from docextract.billing.entitlements import entitlements, job_priority
from docextract.errors import APIError
from docextract.extractions import actions, export, service
from docextract.extractions.models import STATUSES, Extraction, ExtractionResult
from docextract.extractions.representation import public_id
from docextract.extractions.upload import Uploader, create_from_upload
from docextract.extractions.wire import decimal_text, from_wire, to_wire
from docextract.ids import InvalidPublicIdError, decode_public_id, encode_public_id
from docextract.llm.models import LlmCall
from docextract.logs import get_logger
from docextract.orgs.service import member_names
from docextract.storage.base import StorageUnavailableError
from docextract.storage.byo import StoreResolver
from docextract.storage.keys import page_image_key
from docextract.templates.definition import TemplateDefinition
from docextract.templates.service import AUTO, ResolvedTemplate, resolve_template
from docextract.templates.validation import conform, normalize, validate
from docextract.webhooks.models import WebhookDelivery

router = APIRouter(tags=["documents"])
log = get_logger("docextract.dashboard")

Worker = Annotated[OrgContext, Depends(require_permission(Permission.DOCUMENTS_WORK))]
Deleter = Annotated[OrgContext, Depends(require_permission(Permission.DOCUMENTS_DELETE))]
Status = Literal["queued", "processing", "completed", "needs_review", "approved", "failed"]
Source = Literal["api", "dashboard"]
ResultKind = Literal["raw", "validated", "corrected"]
LlmRoute = Literal["extract", "escalate"]

URL_TTL_S = 300
EXPORT_BATCH = 200
MAX_SELECTED = 1000
assert set(STATUSES) == set(Status.__args__)  # type: ignore[attr-defined]


# ---- models ------------------------------------------------------------------------------------------


class DocumentTemplateRef(BaseModel):
    key: str = Field(description="The template key, or `auto` until classification picked one.")
    name: str | None
    version: int | None


class DocumentSummary(BaseModel):
    id: str
    status: Status
    template: DocumentTemplateRef
    file_name: str | None
    file_mime: str
    file_size: int
    pages: int | None
    source: Source
    mode: Literal["live", "test"]
    review_reasons: list[str]
    failure_code: str | None
    run: int = Field(description="Processing runs so far (a re-run starts a new one).")
    created_at: datetime
    completed_at: datetime | None
    approved_at: datetime | None
    purged_at: datetime | None = Field(description="Files and result data removed by the retention period.")


class DocumentPage(BaseModel):
    data: list[DocumentSummary]
    has_more: bool
    next_cursor: str | None


class CheckOut(BaseModel):
    rule: str = Field(description="Rule id, or `format` for a format check.")
    passed: bool
    severity: Literal["error", "warning"] | None = None
    field: str | None = Field(default=None, description="Path of the field at fault (`line_items[1].amount`).")
    detail: str | None = None
    skipped: bool = False


class ValidationOut(BaseModel):
    passed: bool
    checks: list[CheckOut]
    missing_required: list[str]


class ResultOut(BaseModel):
    id: str
    run: int
    kind: ResultKind
    data: dict[str, Any] | None = Field(description="Numbers as decimal strings (D-017).")
    validation: ValidationOut | None
    provider: str | None
    model: str | None
    fallback_depth: int | None
    created_at: datetime
    created_by: str | None = Field(description="Name or email of the member who saved a correction.")


class DocumentTemplate(BaseModel):
    key: str
    name: str
    document_type: str
    version: int
    built_in: bool
    definition: TemplateDefinition = Field(description="Appendix B definition; decimals as strings.")


class ErrorOut(BaseModel):
    code: str
    message: str


class DocumentDetail(DocumentSummary):
    input_route: str | None
    rendered_pages: int = Field(description="Page images available (`/pages/{n}`).")
    llm_route: LlmRoute
    metadata: dict[str, Any]
    classification: dict[str, Any] | None
    uploaded_by: str | None = Field(description="The member, or `API key <name>`.")
    approved_by: str | None
    waiting_for_provider_since: datetime | None
    template_detail: DocumentTemplate | None
    result: ResultOut | None = Field(description="The current result: corrected if saved, else validated.")
    machine: ResultOut | None = Field(description="The pipeline's validated result of the current run.")
    history: list[ResultOut] = Field(description="Every result of every run, newest first.")
    error: ErrorOut | None


class ActivityEvent(BaseModel):
    at: datetime
    type: Literal["uploaded", "audit", "llm_call", "result", "webhook"]
    action: str = Field(description="e.g. `extraction.approved`, `extract`, `validated`, `extraction.completed`.")
    actor: str | None
    run: int | None = None
    detail: dict[str, Any]


class Activity(BaseModel):
    events: list[ActivityEvent]


class CorrectionIn(BaseModel):
    data: dict[str, Any] = Field(description="The whole result in the template's shape; numbers may be strings.")


class ApproveIn(BaseModel):
    data: dict[str, Any] | None = Field(default=None, description="Corrected data to save before approving.")


class RerunIn(BaseModel):
    template: str = Field(max_length=64, description="Template key, or `auto` to classify again.")
    version: int | None = Field(default=None, ge=1, description="A published version; default the latest.")
    route: LlmRoute = "extract"


class ValidateIn(BaseModel):
    template: str = Field(max_length=64)
    version: int | None = Field(default=None, ge=1)
    data: dict[str, Any]


class ValidateOut(BaseModel):
    problems: list[str] = Field(description="Structural problems (`path: message`); validation needs none.")
    data: dict[str, Any] | None = Field(description="The normalized data, numbers as strings.")
    validation: ValidationOut | None


class DocumentFilters(BaseModel):
    status: list[Status] | None = None
    template: str | None = Field(default=None, max_length=64)
    source: Source | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None
    q: str | None = Field(default=None, max_length=200, description="File name, key field values or `ext_…` id.")


class ExportIn(BaseModel):
    format: export.ExportFormat = "csv"
    ids: list[str] | None = Field(
        default=None, max_length=MAX_SELECTED, description="Export exactly these documents (else every match)."
    )
    filters: DocumentFilters = Field(default_factory=DocumentFilters)


# ---- helpers -----------------------------------------------------------------------------------------


def _decode(value: str) -> uuid.UUID:
    try:
        return decode_public_id("ext", value)
    except InvalidPublicIdError:
        raise APIError(404, "not_found", actions.NOT_FOUND) from None


def _actor(request: Request, org: OrgContext) -> actions.Actor:
    return actions.Actor(user_id=org.user_id, ip=client_ip(request))


def _like(text: str) -> str:
    escaped = text.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _filtered(query: Select[Any], filters: DocumentFilters) -> Select[Any]:
    query = query.where(Extraction.deleted_at.is_(None))
    if filters.status:
        query = query.where(Extraction.status.in_(filters.status))
    if filters.template:
        query = query.where(Extraction.template_key == filters.template)
    if filters.source:
        query = query.where(Extraction.source == filters.source)
    if filters.created_after:
        query = query.where(Extraction.created_at >= filters.created_after)
    if filters.created_before:
        query = query.where(Extraction.created_at < filters.created_before)
    if filters.q and filters.q.strip():
        text = filters.q.strip()
        try:
            return query.where(Extraction.id == decode_public_id("ext", text))
        except InvalidPublicIdError:
            pattern = _like(text)
            query = query.where(
                or_(
                    Extraction.search_text.ilike(pattern, escape="\\"), Extraction.file_name.ilike(pattern, escape="\\")
                )
            )
    return query


def _template_ref(extraction: Extraction, template: ResolvedTemplate | None) -> DocumentTemplateRef:
    if template is None:
        return DocumentTemplateRef(key=extraction.template_key, name=None, version=None)
    return DocumentTemplateRef(key=template.key, name=template.name, version=template.version)


def _summary_fields(extraction: Extraction, template: ResolvedTemplate | None) -> dict[str, Any]:
    return {
        "id": public_id(extraction),
        "status": extraction.status,
        "template": _template_ref(extraction, template),
        "file_name": extraction.file_name,
        "file_mime": extraction.file_mime,
        "file_size": extraction.file_size,
        "pages": extraction.page_count,
        "source": extraction.source,
        "mode": extraction.mode,
        "review_reasons": list(extraction.review_reasons),
        "failure_code": extraction.failure_code,
        "run": extraction.run,
        "created_at": extraction.created_at,
        "completed_at": extraction.completed_at,
        "approved_at": extraction.approved_at,
        "purged_at": extraction.purged_at,
    }


def _result_out(row: ExtractionResult, template: ResolvedTemplate | None, names: dict[uuid.UUID, str]) -> ResultOut:
    definition = template.parsed() if template else None
    return ResultOut(
        id=encode_public_id("res", row.id),
        run=row.run,
        kind=row.kind,  # type: ignore[arg-type]
        data=to_wire(definition, row.data) if row.data is not None else None,
        validation=ValidationOut.model_validate(row.validation) if row.validation is not None else None,
        provider=row.provider,
        model=row.model,
        fallback_depth=row.fallback_depth,
        created_at=row.created_at,
        created_by=names.get(row.created_by) if row.created_by else None,
    )


async def _detail(session: AsyncSession, extraction: Extraction) -> DocumentDetail:
    template = await actions.template_of(session, extraction)
    rows = list(
        (
            await session.execute(
                select(ExtractionResult)
                .where(ExtractionResult.extraction_id == extraction.id)
                .order_by(ExtractionResult.created_at.desc(), ExtractionResult.id.desc())
            )
        ).scalars()
    )
    user_ids = {row.created_by for row in rows if row.created_by}
    user_ids |= {user for user in (extraction.user_id, extraction.approved_by) if user}
    names = await member_names(session, user_ids)
    current = (await service.current_results(session, [extraction.id])).get(extraction.id)
    key_name = None
    if extraction.api_key_id is not None:
        key_name = (await session.execute(select(ApiKey.name).where(ApiKey.id == extraction.api_key_id))).scalar()
    uploaded_by = names.get(extraction.user_id) if extraction.user_id else None
    if uploaded_by is None and key_name is not None:
        uploaded_by = f"API key {key_name}"
    return DocumentDetail(
        **_summary_fields(extraction, template),
        input_route=extraction.input_route,
        rendered_pages=extraction.rendered_pages,
        llm_route=extraction.llm_route,  # type: ignore[arg-type]
        metadata=to_wire(None, extraction.meta_data),
        classification=to_wire(None, extraction.classification) if extraction.classification else None,
        uploaded_by=uploaded_by,
        approved_by=names.get(extraction.approved_by) if extraction.approved_by else None,
        waiting_for_provider_since=extraction.unavailable_since,
        template_detail=DocumentTemplate(
            key=template.key,
            name=template.name,
            document_type=template.document_type,
            version=template.version,
            built_in=template.built_in,
            definition=template.parsed(),
        )
        if template
        else None,
        result=_result_out(current.result, template, names) if current else None,
        machine=_result_out(current.machine, template, names) if current and current.machine else None,
        # Earlier runs may have used another template: their numbers are converted without it.
        history=[_result_out(row, template if row.run == extraction.run else None, names) for row in rows],
        error=ErrorOut(
            code=extraction.failure_code or "extraction_failed",
            message=extraction.failure_message or "The extraction failed.",
        )
        if extraction.status == "failed"
        else None,
    )


async def _templates_for(session: AsyncSession, extractions: list[Extraction]) -> dict[uuid.UUID, ResolvedTemplate]:
    return await service.template_versions(
        session, {row.template_version_id for row in extractions if row.template_version_id}
    )


# ---- list, detail, activity --------------------------------------------------------------------------


@router.get("/extractions", operation_id="listDocuments")
async def list_documents(
    org: Worker,
    status: Annotated[list[Status] | None, Query(description="Any of these statuses.")] = None,
    template: Annotated[str | None, Query(max_length=64)] = None,
    source: Source | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    q: Annotated[str | None, Query(max_length=200, description="File name, key field values or `ext_…`.")] = None,
    order: Annotated[Literal["newest", "oldest"], Query(description="`oldest`: the review queue.")] = "newest",
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    cursor: Annotated[str | None, Query(description="`next_cursor` of the previous page.")] = None,
) -> DocumentPage:
    filters = DocumentFilters(
        status=status, template=template, source=source, created_after=created_after, created_before=created_before, q=q
    )
    query = _filtered(select(Extraction), filters)
    if cursor is not None:
        try:
            after = decode_public_id("ext", cursor)
        except InvalidPublicIdError:
            raise APIError(400, "invalid_request", "`cursor` is not a valid cursor.") from None
        query = query.where(Extraction.id > after if order == "oldest" else Extraction.id < after)
    query = query.order_by(Extraction.id.asc() if order == "oldest" else Extraction.id.desc()).limit(limit + 1)
    async with org.session() as session:
        rows = list((await session.execute(query)).scalars())
        page = rows[:limit]
        templates = await _templates_for(session, page)
    has_more = len(rows) > limit
    return DocumentPage(
        data=[
            DocumentSummary(
                **_summary_fields(row, templates.get(row.template_version_id) if row.template_version_id else None)
            )
            for row in page
        ],
        has_more=has_more,
        next_cursor=public_id(page[-1]) if has_more else None,
    )


@router.get("/extractions/{extraction_id}", operation_id="getDocument")
async def get_document(extraction_id: str, org: Worker) -> DocumentDetail:
    async with org.session() as session:
        extraction = await actions.load(session, _decode(extraction_id))
        return await _detail(session, extraction)


@router.get("/extractions/{extraction_id}/activity", operation_id="getDocumentActivity")
async def get_document_activity(extraction_id: str, org: Worker) -> Activity:
    """Upload, processing runs (LLM calls, results), corrections, approvals, re-runs and webhook deliveries."""
    async with org.session() as session:
        extraction = await actions.load(session, _decode(extraction_id))
        subject = public_id(extraction)
        audits = (
            await session.execute(
                select(AuditLogEntry).where(AuditLogEntry.subject == subject).order_by(AuditLogEntry.id)
            )
        ).scalars()
        audit_rows = list(audits)
        calls = list(
            (
                await session.execute(
                    select(LlmCall)
                    .where(LlmCall.extraction_id == extraction.id, LlmCall.template_test_id.is_(None))
                    .order_by(LlmCall.created_at, LlmCall.id)
                )
            ).scalars()
        )
        results = list(
            (
                await session.execute(
                    select(ExtractionResult)
                    .where(ExtractionResult.extraction_id == extraction.id, ExtractionResult.kind == "validated")
                    .order_by(ExtractionResult.created_at)
                )
            ).scalars()
        )
        deliveries = list(
            (
                await session.execute(
                    select(WebhookDelivery)
                    .where(WebhookDelivery.extraction_id == extraction.id)
                    .order_by(WebhookDelivery.created_at)
                )
            ).scalars()
        )
        user_ids = {row.actor_user_id for row in audit_rows if row.actor_user_id}
        if extraction.user_id:
            user_ids.add(extraction.user_id)
        names = await member_names(session, user_ids)
        key_names: dict[uuid.UUID, str] = {}
        key_ids = {row.actor_api_key_id for row in audit_rows if row.actor_api_key_id}
        if extraction.api_key_id:
            key_ids.add(extraction.api_key_id)
        if key_ids:
            key_names = {
                row.id: row.name
                for row in (await session.execute(select(ApiKey.id, ApiKey.name).where(ApiKey.id.in_(key_ids)))).all()
            }

    def who(user_id: uuid.UUID | None, key_id: uuid.UUID | None) -> str | None:
        if user_id is not None:
            return names.get(user_id, "a former member")
        if key_id is not None:
            return f"API key {key_names.get(key_id, 'deleted')}"
        return None

    events = [
        ActivityEvent(
            at=extraction.created_at,
            type="uploaded",
            action="uploaded",
            actor=who(extraction.user_id, extraction.api_key_id),
            run=1,
            detail={"source": extraction.source, "file_name": extraction.file_name, "pages": extraction.page_count},
        )
    ]
    events += [
        ActivityEvent(
            at=row.created_at,
            type="audit",
            action=row.action,
            actor=who(row.actor_user_id, row.actor_api_key_id),
            run=row.meta.get("run") if isinstance(row.meta.get("run"), int) else None,
            detail=to_wire(None, row.meta),
        )
        for row in audit_rows
    ]
    events += [
        ActivityEvent(
            at=call.created_at,
            type="llm_call",
            action=call.purpose,
            actor=None,
            detail={
                "provider": call.provider,
                "model": call.model,
                "status": call.status,
                "error_class": call.error_class,
                "attempt": call.attempt,
                "fallback_depth": call.fallback_depth,
                "latency_ms": call.latency_ms,
                "input_tokens": call.input_tokens,
                "output_tokens": call.output_tokens,
                "cost_usd": decimal_text(call.cost_usd),
            },
        )
        for call in calls
    ]
    events += [
        ActivityEvent(
            at=row.created_at,
            type="result",
            action="validated",
            actor=None,
            run=row.run,
            detail={
                "provider": row.provider,
                "model": row.model,
                "fallback_depth": row.fallback_depth,
                "passed": (row.validation or {}).get("passed"),
            },
        )
        for row in results
    ]
    events += [
        ActivityEvent(
            at=row.created_at,
            type="webhook",
            action=row.event,
            actor=None,
            detail={
                "status": row.status,
                "attempts": row.attempts,
                "last_status_code": row.last_status_code,
                "delivery_id": encode_public_id("whd", row.id),
            },
        )
        for row in deliveries
        if row.kind != "test"
    ]
    events.sort(key=lambda event: event.at)
    return Activity(events=events)


# ---- files -------------------------------------------------------------------------------------------


class FileLink(BaseModel):
    url: str


class PageLink(FileLink):
    number: int


class DocumentFiles(BaseModel):
    """Signed URLs (five minutes): the SPA can't send `X-DocExtract-Org` from an `<img>`, so it asks here."""

    original: FileLink | None = Field(description="The uploaded file (downloads as an attachment); null once purged.")
    pages: list[PageLink] = Field(description="Rendered page images (JPEG, long edge ≤ 2,000 px).")
    expires_at: datetime


@router.get("/extractions/{extraction_id}/files", operation_id="getDocumentFiles")
async def get_document_files(extraction_id: str, request: Request, org: Worker) -> DocumentFiles:
    stores: StoreResolver = request.app.state.stores
    now = clock.utcnow()
    try:
        async with org.session() as session:
            extraction = await actions.load(session, _decode(extraction_id))
            store = await stores.get(session, extraction.storage_config_id)
        config_id = extraction.storage_config_id
        original = (
            FileLink(
                url=await stores.signed_url(
                    store,
                    config_id,
                    org.org_id,
                    extraction.storage_key,
                    content_type=extraction.file_mime,
                    disposition="attachment",
                    ttl_s=URL_TTL_S,
                )
            )
            if extraction.storage_key
            else None
        )
        pages = [
            PageLink(
                number=n,
                url=await stores.signed_url(
                    store,
                    config_id,
                    org.org_id,
                    page_image_key(org.org_id, extraction.id, n),
                    content_type="image/jpeg",
                    ttl_s=URL_TTL_S,
                ),
            )
            for n in range(1, extraction.rendered_pages + 1)
        ]
    except StorageUnavailableError as exc:
        log.error("signed_url_storage_unavailable", error=str(exc))
        raise APIError(503, "storage_unavailable", "Storage is temporarily unavailable. Retry later.") from None
    return DocumentFiles(original=original, pages=pages, expires_at=now + timedelta(seconds=URL_TTL_S))


# ---- upload ------------------------------------------------------------------------------------------


class UploadAccepted(BaseModel):
    id: str
    status: Literal["queued"]


@router.post(
    "/extractions",
    status_code=202,
    operation_id="uploadDocument",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": ["file"],
                        "properties": {
                            "file": {"type": "string", "format": "binary"},
                            "template": {"type": "string"},
                            "template_version": {"type": "integer"},
                            "metadata": {"type": "string"},
                        },
                    }
                }
            },
        }
    },
    response_model=UploadAccepted,
)
async def upload_document(request: Request, org: Worker) -> Response:
    """Upload from the dashboard (upload playground): the `/v1` upload with the member as uploader —
    always live, counted against the organization's upload rate limit."""
    await enforce_org_limits(request, org.org_id, "upload")
    return await create_from_upload(
        request, Uploader(org_id=org.org_id, source="dashboard", mode="live", user_id=org.user_id)
    )


# ---- review: correct, validate, approve, re-run, delete ----------------------------------------------


async def _resolve(session: AsyncSession, key: str, version: int | None) -> ResolvedTemplate:
    template = await resolve_template(session, key, version)
    if template is None:
        detail = f"version {version} of " if version else ""
        raise APIError(404, "template_not_found", f"No published {detail}template `{key}`.", template=key)
    return template


@router.put("/extractions/{extraction_id}/correction", operation_id="saveDocumentCorrection")
async def save_correction(extraction_id: str, body: CorrectionIn, request: Request, org: Worker) -> DocumentDetail:
    """Save the reviewer's data as the corrected result (validated on the server) without approving."""
    now = clock.utcnow()
    async with org.session() as session:
        extraction = await actions.load(session, _decode(extraction_id), for_update=True)
        if extraction.status not in actions.APPROVABLE:
            raise APIError(
                400,
                "invalid_request",
                f"Only completed or needs_review documents can be corrected (this one is {extraction.status}).",
                status=extraction.status,
            )
        template = await actions.template_of(session, extraction)
        if template is None:
            raise APIError(400, "invalid_request", "This document has no template to validate data against.")
        data = from_wire(template.parsed(), body.data)
        current = (await service.current_results(session, [extraction.id])).get(extraction.id)
        before = current.result.data if current else None
        row = await actions.save_correction(
            session, extraction=extraction, template=template, data=data, actor=_actor(request, org), now=now
        )
        changed = corrected_paths(template.parsed(), before, row.data or {})
        await record(
            session,
            "extraction.corrected",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            subject=public_id(extraction),
            meta={"run": extraction.run, "fields": changed[:50], "passed": (row.validation or {}).get("passed")},
            ip=client_ip(request),
        )
        return await _detail(session, extraction)


@router.post("/validate", operation_id="validateData")
async def validate_data(body: ValidateIn, org: Worker) -> ValidateOut:
    """Run the rules engine on edited data without saving it (§11: one implementation, on the server)."""
    async with org.session() as session:
        template = await _resolve(session, body.template, body.version)
    definition = template.parsed()
    data = from_wire(definition, body.data)
    problems = conform(definition, data)
    if problems:
        return ValidateOut(problems=problems, data=None, validation=None)
    normalized = normalize(definition, data)
    return ValidateOut(
        problems=[],
        data=to_wire(definition, normalized),
        validation=ValidationOut.model_validate(validate(definition, normalized).as_json()),
    )


@router.post("/extractions/{extraction_id}/approve", operation_id="approveDocument")
async def approve_document(extraction_id: str, body: ApproveIn, request: Request, org: Worker) -> DocumentDetail:
    async with org.session() as session:
        extraction = await actions.load(session, _decode(extraction_id), for_update=True)
        data = None
        if body.data is not None:
            template = await actions.template_of(session, extraction)
            data = from_wire(template.parsed(), body.data) if template else body.data
        await actions.approve(
            session,
            request.app.state.job_queue,
            extraction=extraction,
            data=data,
            actor=_actor(request, org),
            now=clock.utcnow(),
        )
        return await _detail(session, extraction)


@router.post("/extractions/{extraction_id}/rerun", operation_id="rerunDocument")
async def rerun_document(extraction_id: str, body: RerunIn, request: Request, org: Worker) -> DocumentDetail:
    """Process the document again as a new run — optionally with another template / version, or directly on
    the `escalate` route. The pages are reserved (charged) again."""
    if body.route == "escalate" and not request.app.state.llm_status.escalate:
        raise APIError(400, "invalid_request", "No escalate route is configured on this instance.", field="route")
    if body.template == AUTO and body.version is not None:
        raise APIError(400, "invalid_request", "`version` needs an explicit template key.", field="version")
    async with org.session() as session:
        ent = await entitlements(session, request.app.state.settings, org.org_id)
        if body.template == AUTO:
            ent.require("auto_classify")
        extraction = await actions.load(session, _decode(extraction_id), for_update=True)
        template = None if body.template == AUTO else await _resolve(session, body.template, body.version)
        await actions.rerun(
            session,
            request.app.state.job_queue,
            request.app.state.credits,
            extraction=extraction,
            template=template,
            route=body.route,
            actor=_actor(request, org),
            now=clock.utcnow(),
            priority=job_priority(ent),
        )
        return await _detail(session, extraction)


@router.delete("/extractions/{extraction_id}", operation_id="deleteDocument")
async def delete_document(extraction_id: str, request: Request, org: Deleter) -> Done:
    await actions.delete(
        org.session,
        request.app.state.stores,
        request.app.state.credits,
        org_id=org.org_id,
        extraction_id=_decode(extraction_id),
        actor=_actor(request, org),
        now=clock.utcnow(),
    )
    return Done()


# ---- export ------------------------------------------------------------------------------------------


async def _export_query(org: OrgContext, body: ExportIn) -> Select[Any]:
    if body.ids is not None:
        ids = []
        for value in body.ids:
            try:
                ids.append(decode_public_id("ext", value))
            except InvalidPublicIdError:
                raise APIError(400, "invalid_request", f"`{value}` is not a document id.", field="ids") from None
        return select(Extraction).where(Extraction.id.in_(ids), Extraction.deleted_at.is_(None))
    query = _filtered(select(Extraction), body.filters)
    async with org.session() as session:
        count = (await session.execute(select(func.count()).select_from(query.subquery()))).scalar_one()
    if count > export.EXPORT_LIMIT:
        raise APIError(
            400,
            "invalid_request",
            f"{count} documents match; an export holds at most {export.EXPORT_LIMIT}. Narrow the filters.",
            matches=count,
            limit=export.EXPORT_LIMIT,
        )
    return query


def _export_data(
    row: Extraction, current: service.CurrentResult | None, definitions: dict[uuid.UUID, TemplateDefinition]
) -> dict[str, Any] | None:
    if current is None or current.result.data is None or row.status == "failed":
        return None
    definition = definitions.get(row.template_version_id) if row.template_version_id else None
    # JSONB doesn't keep key order: `normalize` rebuilds the objects in definition order.
    return normalize(definition, current.result.data) if definition else current.result.data


async def _batches(org: OrgContext, query: Select[Any]) -> AsyncIterator[list[export.ExportRow]]:
    """The documents newest first, in batches, each read in its own short transaction."""
    after: uuid.UUID | None = None
    while True:
        batch_query = query.order_by(Extraction.id.desc()).limit(EXPORT_BATCH)
        if after is not None:
            batch_query = batch_query.where(Extraction.id < after)
        async with org.session() as session:
            rows = list((await session.execute(batch_query)).scalars())
            if not rows:
                return
            templates = await _templates_for(session, rows)
            results = await service.current_results(session, [row.id for row in rows])
        definitions = {version_id: template.parsed() for version_id, template in templates.items()}
        yield [
            export.ExportRow(
                base={
                    "id": public_id(row),
                    "status": row.status,
                    "template": row.template_key,
                    "template_version": templates[row.template_version_id].version
                    if row.template_version_id in templates
                    else None,
                    "file_name": row.file_name,
                    "source": row.source,
                    "pages": row.page_count,
                    "review_reasons": " ".join(row.review_reasons) or None,
                    "failure_code": row.failure_code,
                    "created_at": row.created_at,
                    "completed_at": row.completed_at,
                    "approved_at": row.approved_at,
                },
                data=_export_data(row, results.get(row.id), definitions),
            )
            for row in rows
        ]
        if len(rows) < EXPORT_BATCH:
            return
        after = rows[-1].id


async def _layout(org: OrgContext, query: Select[Any]) -> export.Layout:
    version_ids = query.with_only_columns(Extraction.template_version_id).distinct().order_by(None)
    async with org.session() as session:
        ids = {value for value in (await session.execute(version_ids)).scalars() if value is not None}
        templates = await service.template_versions(session, ids)
    ordered = sorted(templates.values(), key=lambda template: (template.key, template.version))
    return export.layout_for(template.parsed() for template in ordered)


@router.post(
    "/extractions/export",
    operation_id="exportDocuments",
    responses={
        200: {
            "description": "The export file (attachment).",
            "content": {
                "text/csv": {"schema": {"type": "string"}},
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                },
            },
        }
    },
    response_class=Response,
)
async def export_documents(body: ExportIn, request: Request, org: Worker) -> Response:
    """Selected documents (`ids`) or every document matching `filters` (at most 10,000), as CSV or XLSX."""
    query = await _export_query(org, body)
    layout = await _layout(org, query)
    now = clock.utcnow()
    name = export.file_name(body.format, now)
    async with org.session() as session:
        await record(
            session,
            "extractions.exported",
            organization_id=org.org_id,
            actor_user_id=org.user_id,
            meta={"format": body.format, "selected": len(body.ids) if body.ids is not None else None},
            ip=client_ip(request),
        )
    disposition = {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"}
    if body.format == "csv":

        async def chunks() -> AsyncIterator[bytes]:
            yield export.csv_chunk([export.header(layout)], first=True)
            async for batch in _batches(org, query):
                yield export.csv_chunk([export.row_cells(row, layout) for row in batch])

        return StreamingResponse(chunks(), media_type="text/csv; charset=utf-8", headers=disposition)

    handle, temp_name = tempfile.mkstemp(prefix="dx-export-", suffix=".xlsx")
    os.close(handle)
    path = Path(temp_name)
    try:
        workbook = await asyncio.to_thread(export.XlsxExport, path, layout)
        try:
            async for batch in _batches(org, query):
                await asyncio.to_thread(workbook.add, batch)
        finally:
            await asyncio.to_thread(workbook.close)
    except BaseException:
        await asyncio.to_thread(path.unlink, missing_ok=True)
        raise
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers=disposition,
        background=BackgroundTask(path.unlink, missing_ok=True),
    )

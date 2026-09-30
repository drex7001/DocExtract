"""Public API shapes (ARCHITECTURE.md §9, Appendix A.1) for the OpenAPI contract.

Handlers return `DecimalJSONResponse` bodies built by `representation.py` so money in `data` stays
exact (FastAPI's encoders would turn Decimals into floats); these models describe the same shapes
for `openapi/public.json` and the Scalar reference.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Status = Literal["queued", "processing", "completed", "needs_review", "approved", "failed"]


class ExtractionCreated(BaseModel):
    id: str = Field(examples=["ext_01JAB3XK9V0Q5W3N7T2H8R4M6P"])
    status: Literal["queued"]


class TemplateRef(BaseModel):
    key: str = Field(description="Template key, or `auto` until classification picks one.")
    version: int | None


class DocumentInfo(BaseModel):
    type: str | None = Field(description="Document type of the template (e.g. `invoice`).")
    pages: int | None
    input_route: Literal["text", "image", "mixed"] | None
    file_name: str | None


class ValidationCheck(BaseModel):
    rule: str
    passed: bool
    severity: Literal["error", "warning"] | None = None
    field: str | None = None
    detail: str | None = None
    skipped: bool | None = Field(default=None, description="True when the rule's inputs were null.")


class Validation(BaseModel):
    passed: bool
    checks: list[ValidationCheck]
    missing_required: list[str] = Field(default_factory=list)


class Review(BaseModel):
    required: bool
    reasons: list[str]


class ResultMeta(BaseModel):
    provider: str | None
    model: str | None
    fallback: bool | None
    schema_version: str


class JobError(BaseModel):
    code: Literal[
        "pdf_encrypted",
        "pdf_corrupt",
        "too_many_pages",
        "image_unreadable",
        "not_a_document",
        "extraction_failed",
        "provider_unavailable",
    ]
    message: str


class Extraction(BaseModel):
    id: str
    status: Status
    template: TemplateRef
    document: DocumentInfo
    data: dict[str, Any] | None = Field(
        description="Corrected result if one exists, else the validated result; money as exact JSON numbers."
    )
    validation: Validation | None
    review: Review
    metadata: dict[str, Any]
    meta: ResultMeta
    error: JobError | None = Field(default=None, description="Present when `status` is `failed`.")
    created_at: datetime
    completed_at: datetime | None
    approved_at: datetime | None
    purged_at: datetime | None = Field(
        description="When the organization's retention period removed the files and result data (`data` is "
        "then null); null while they are kept."
    )


class ExtractionList(BaseModel):
    data: list[Extraction]
    has_more: bool
    next_cursor: str | None = Field(description="Pass as `cursor` to get the next page.")


class ExtractionDeleted(BaseModel):
    id: str
    deleted: Literal[True]


class TemplateSummary(BaseModel):
    key: str
    name: str
    document_type: str
    version: int
    built_in: bool


class TemplateDetail(TemplateSummary):
    model_config = ConfigDict(populate_by_name=True)

    definition: dict[str, Any] = Field(description="The template definition (Appendix B).")
    json_schema: dict[str, Any] = Field(
        alias="schema", description="The compiled portable JSON Schema the extraction must match."
    )


class TemplateList(BaseModel):
    data: list[TemplateSummary]


class Usage(BaseModel):
    period_start: datetime
    period_end: datetime
    pages_used: int
    pages_included: int | None = Field(description="Null when unlimited.")
    credits_remaining: int | None = Field(description="Null when unlimited.")
    unlimited: bool
    test_pages_today: int = Field(description="Pages uploaded with test keys today (UTC).")
    test_pages_daily_limit: int


class ErrorBody(BaseModel):
    code: str
    message: str
    request_id: str


class ErrorEnvelope(BaseModel):
    error: ErrorBody


def error_responses(*codes: int) -> dict[int | str, dict[str, Any]]:
    """OpenAPI `responses` entries for the Appendix A.2 error envelope."""
    descriptions = {
        400: "`invalid_request`, `invalid_metadata`, `invalid_webhook_url`",
        401: "`invalid_api_key`",
        402: "`insufficient_credits` (Cloud)",
        403: "`key_revoked`, `insufficient_scope`, `feature_not_in_plan`, `test_key_limit_reached`",
        404: "`not_found`, `template_not_found`",
        409: "`idempotency_conflict`",
        413: "`file_too_large`",
        415: "`unsupported_file_type`",
        422: "`too_many_pages`",
        429: "`rate_limited`",
        503: "`storage_unavailable`",
    }
    return {code: {"model": ErrorEnvelope, "description": descriptions[code]} for code in codes}

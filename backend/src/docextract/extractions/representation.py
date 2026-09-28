"""The public representation of an extraction (ARCHITECTURE.md Appendix A.1). Plain dicts so
`DecimalJSONResponse` writes money in `data` verbatim."""

from __future__ import annotations

from typing import Any

from docextract.extractions.models import RUNNING_STATUSES, Extraction, ExtractionResult
from docextract.ids import encode_public_id
from docextract.templates.service import ResolvedTemplate

# Version of the response format (D-019), not of the API.
SCHEMA_VERSION = "1.0"
POLL_AFTER_S = 3


def public_id(extraction: Extraction) -> str:
    return encode_public_id("ext", extraction.id)


def represent(
    extraction: Extraction, template: ResolvedTemplate | None, result: ExtractionResult | None
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": public_id(extraction),
        "status": extraction.status,
        "template": {
            "key": template.key if template else extraction.template_key,
            "version": template.version if template else None,
        },
        "document": {
            "type": template.document_type if template else None,
            "pages": extraction.page_count,
            "input_route": extraction.input_route,
            "file_name": extraction.file_name,
        },
        "data": result.data if result else None,
        "validation": result.validation if result else None,
        "review": {"required": extraction.status == "needs_review", "reasons": list(extraction.review_reasons)},
        "metadata": extraction.meta_data,
        "meta": {
            "provider": result.provider if result else None,
            "model": result.model if result else None,
            "fallback": None,  # recorded by the router from M4
            "schema_version": SCHEMA_VERSION,
        },
        "created_at": extraction.created_at,
        "completed_at": extraction.completed_at,
        "approved_at": extraction.approved_at,
    }
    if extraction.status == "failed":
        body["data"] = None
        body["error"] = {
            "code": extraction.failure_code or "extraction_failed",
            "message": extraction.failure_message or "The extraction failed.",
        }
    return body


def poll_headers(extraction: Extraction) -> dict[str, str]:
    """`Retry-After: 3` while the extraction is still running (Appendix A.1)."""
    return {"Retry-After": str(POLL_AFTER_S)} if extraction.status in RUNNING_STATUSES else {}

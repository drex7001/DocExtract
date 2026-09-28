"""`GET /v1/usage` (ARCHITECTURE.md §9): pages used in the current period and what remains. With
`NoopCredits` (self-host) the period is the calendar month (UTC) and nothing is limited (D-014)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

from docextract import clock
from docextract.auth.api_keys import ApiKeyContext, require_scope
from docextract.billing.credits import Credits
from docextract.db.engine import Database
from docextract.db.rls import tenant_session
from docextract.extractions.schemas import Usage, error_responses
from docextract.extractions.service import TEST_KEY_DAILY_PAGES, test_pages_today
from docextract.responses import DecimalJSONResponse

router = APIRouter(tags=["Usage"])


@router.get(
    "/usage",
    response_model=Usage,
    responses=error_responses(401, 403, 429),
    operation_id="getUsage",
    summary="Get usage",
)
async def get_usage(
    request: Request, api_key: Annotated[ApiKeyContext, Depends(require_scope("extractions:read"))]
) -> Response:
    """Pages used this period, included pages and remaining credits (null when unlimited), and the
    test-key pages used today."""
    db: Database = request.app.state.db
    credits: Credits = request.app.state.credits
    now = clock.utcnow()
    async with tenant_session(db, api_key.org_id) as session:
        usage = await credits.usage(session, org_id=api_key.org_id, now=now)
        test_pages = await test_pages_today(session, api_key.org_id, now)
    return DecimalJSONResponse(
        {
            "period_start": usage.period_start,
            "period_end": usage.period_end,
            "pages_used": usage.pages_used,
            "pages_included": usage.pages_included,
            "credits_remaining": usage.credits_remaining,
            "unlimited": usage.unlimited,
            "test_pages_today": test_pages,
            "test_pages_daily_limit": TEST_KEY_DAILY_PAGES,
        }
    )

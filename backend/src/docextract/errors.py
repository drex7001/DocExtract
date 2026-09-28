"""Error envelope and handlers (ARCHITECTURE.md Appendix A.2).

Shape: `{"error": {"code": "...", "message": "...", "request_id": "req_...", ...extra}}`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response

from docextract.requestctx import current_request_id
from docextract.responses import DecimalJSONResponse


class APIError(Exception):
    """Raise from anywhere in request handling to return an Appendix A.2 error response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.headers = headers
        self.extra = extra


def error_body(code: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, **extra, "request_id": current_request_id()}}


def error_response(
    status_code: int, code: str, message: str, *, headers: Mapping[str, str] | None = None, **extra: Any
) -> Response:
    return DecimalJSONResponse(error_body(code, message, **extra), status_code=status_code, headers=headers)


# Default code/message for framework-raised HTTP errors that did not come from an APIError.
_HTTP_DEFAULTS: dict[int, tuple[str, str]] = {
    400: ("invalid_request", "Invalid request."),
    404: ("not_found", "Not found."),
    405: ("invalid_request", "Method not allowed."),
}


async def _api_error_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, APIError)
    return error_response(exc.status_code, exc.code, exc.message, headers=exc.headers, **exc.extra)


async def _http_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StarletteHTTPException)
    code, message = _HTTP_DEFAULTS.get(
        exc.status_code,
        ("internal_error", "Internal server error.")
        if exc.status_code >= 500
        else ("invalid_request", "Invalid request."),
    )
    return error_response(exc.status_code, code, message, headers=exc.headers)


async def _validation_error_handler(request: Request, exc: Exception) -> Response:
    # FastAPI's default is 422; Appendix A.2 reserves 422 for too_many_pages (D-019).
    assert isinstance(exc, RequestValidationError)
    details = [
        {"loc": [str(part) for part in error.get("loc", ())], "message": str(error.get("msg", ""))}
        for error in exc.errors()
    ]
    return error_response(400, "invalid_request", "The request is invalid.", details=details)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(APIError, _api_error_handler)
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)
    app.add_exception_handler(RequestValidationError, _validation_error_handler)

"""Response classes. `DecimalJSONResponse` writes Decimals verbatim (see jsonutil).

FastAPI's own encoders turn Decimal into float (no response_model) or string (response_model), so
endpoints that return money must return a `DecimalJSONResponse` instance explicitly.
"""

from __future__ import annotations

from typing import Any

from starlette.responses import JSONResponse

from docextract import jsonutil


class DecimalJSONResponse(JSONResponse):
    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return jsonutil.dumps(content)

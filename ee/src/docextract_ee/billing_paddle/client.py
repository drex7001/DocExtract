"""A thin Paddle Billing API client over httpx (no SDK: §10.7 keeps direct dependencies few). Every call sends the
API key and `Paddle-Version: 1`; error envelopes (`{"error": {"code", "detail"}}`) and transport failures become
`BillingProviderError`."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Literal

import httpx

from docextract import jsonutil
from docextract.billing.provider import BillingProviderError

API_URLS = {"production": "https://api.paddle.com", "sandbox": "https://sandbox-api.paddle.com"}
TIMEOUT_S = 15.0


class PaddleClient:
    def __init__(
        self,
        api_key: str,
        environment: Literal["sandbox", "production"],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.http = httpx.AsyncClient(
            base_url=API_URLS[environment],
            headers={"Authorization": f"Bearer {api_key}", "Paddle-Version": "1", "Accept": "application/json"},
            timeout=TIMEOUT_S,
            transport=transport,
        )

    async def request(
        self, method: str, path: str, *, json: dict[str, Any] | None = None, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        try:
            response = await self.http.request(
                method,
                path,
                content=jsonutil.dumps(json) if json is not None else None,
                headers={"Content-Type": "application/json"} if json is not None else None,
                params=params,
            )
        except httpx.HTTPError as exc:
            raise BillingProviderError(f"Paddle is unreachable ({type(exc).__name__})") from exc
        try:
            body: dict[str, Any] = jsonutil.loads(response.content) if response.content else {}
        except ValueError:
            body = {}
        if response.status_code >= 400:
            error: dict[str, Any] = body["error"] if isinstance(body.get("error"), dict) else {}
            code = error.get("code") or f"http_{response.status_code}"
            detail = error.get("detail") or response.reason_phrase
            raise BillingProviderError(f"{code}: {detail}")
        return body

    async def data(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        body = await self.request(method, path, **kwargs)
        data = body.get("data")
        if not isinstance(data, dict):
            raise BillingProviderError(f"unexpected Paddle response to {method} {path}")
        return data

    async def paginate(self, path: str, params: dict[str, Any]) -> AsyncIterator[dict[str, Any]]:
        """Every entity of a list endpoint, following `meta.pagination.next`."""
        next_url: str | None = path
        query: dict[str, Any] | None = params
        while next_url:
            body = await self.request("GET", next_url, params=query)
            for entity in body.get("data") or []:
                if isinstance(entity, dict):
                    yield entity
            pagination = (body.get("meta") or {}).get("pagination") or {}
            next_url = pagination.get("next") if pagination.get("has_more") else None
            query = None  # `next` is a complete URL with its own query

    async def aclose(self) -> None:
        await self.http.aclose()

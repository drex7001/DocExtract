from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

from docextract.app import create_app
from docextract.errors import APIError
from docextract.logs import configure_logging
from docextract.openapi_export import internal_spec, public_spec

from .conftest import make_settings

REQUEST_ID = re.compile(r"^req_[0-9A-Z]{26}$")


class Body(BaseModel):
    count: int


def _with_test_routes(app: FastAPI) -> FastAPI:
    router = APIRouter(prefix="/v1/_test")

    @router.post("/validate")
    async def validate(body: Body) -> dict[str, int]:
        return {"count": body.count}

    @router.get("/boom")
    async def boom() -> None:
        raise RuntimeError("kaboom")

    @router.get("/api-error")
    async def api_error() -> None:
        raise APIError(402, "insufficient_credits", "Not enough credits.", pages_required=3, pages_remaining=1)

    app.include_router(router)
    return app


async def test_healthz_has_request_id_and_security_headers(make_client: Callable[..., Any]) -> None:
    client = await make_client()
    response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert REQUEST_ID.match(response.headers["x-request-id"])
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert "strict-transport-security" not in response.headers  # http://localhost


async def test_hsts_only_with_https_base_url(make_client: Callable[..., Any]) -> None:
    client = await make_client(make_settings(public_base_url="https://dx.example.com"))
    response = await client.get("/healthz")
    assert response.headers["strict-transport-security"].startswith("max-age=")


async def test_unknown_api_path_is_json_404_envelope(make_client: Callable[..., Any]) -> None:
    client = await make_client()
    response = await client.get("/v1/nope")
    assert response.status_code == 404
    body = response.json()
    assert body == {
        "error": {"code": "not_found", "message": "Not found.", "request_id": response.headers["x-request-id"]}
    }


async def test_wrong_method_on_known_route_is_405_envelope(make_client: Callable[..., Any]) -> None:
    client = await make_client()
    response = await client.post("/healthz")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "invalid_request"


async def test_validation_errors_are_400_invalid_request(make_client: Callable[..., Any]) -> None:
    client = await make_client(app=_with_test_routes(create_app(make_settings())))
    response = await client.post("/v1/_test/validate", json={"count": "many"})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_request"
    assert error["details"][0]["loc"] == ["body", "count"]
    assert error["request_id"] == response.headers["x-request-id"]


async def test_api_error_carries_extra_fields(make_client: Callable[..., Any]) -> None:
    client = await make_client(app=_with_test_routes(create_app(make_settings())))
    response = await client.get("/v1/_test/api-error")
    assert response.status_code == 402
    assert response.json()["error"] == {
        "code": "insufficient_credits",
        "message": "Not enough credits.",
        "pages_required": 3,
        "pages_remaining": 1,
        "request_id": response.headers["x-request-id"],
    }


async def test_unhandled_exception_is_500_envelope_with_headers(make_client: Callable[..., Any]) -> None:
    client = await make_client(app=_with_test_routes(create_app(make_settings())))
    response = await client.get("/v1/_test/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "kaboom" not in response.text  # no internals leak to clients
    assert REQUEST_ID.match(response.headers["x-request-id"])
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_readyz_checks_the_database(make_client: Callable[..., Any], migrated_database: str) -> None:
    client = await make_client()
    response = await client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "storage": "ok"}}


async def test_readyz_reports_unavailable_database(make_client: Callable[..., Any]) -> None:
    client = await make_client(make_settings(database_url="postgresql+asyncpg://nobody:x@127.0.0.1:1/none"))
    response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable", "checks": {"database": "unavailable", "storage": "ok"}}


async def test_meta_reports_edition_and_plugins(make_client: Callable[..., Any]) -> None:
    client = await make_client()
    body = (await client.get("/api/internal/meta")).json()
    assert body["name"] == "DocExtract"
    assert body["edition"] == "community"  # ee installed but not licensed, or ee removed
    assert body["deployment_mode"] == "selfhost"
    assert isinstance(body["plugins"], list)

    cloud = await make_client(make_settings(deployment_mode="cloud", public_base_url="https://dx.example.com"))
    assert (await cloud.get("/api/internal/meta")).json()["edition"] == "cloud"


def test_internal_routes_are_excluded_from_the_public_spec() -> None:
    app = create_app(make_settings())
    public_paths = set(public_spec(app)["paths"])
    internal_paths = set(internal_spec(app)["paths"])
    assert all(path.startswith("/v1") for path in public_paths)
    assert "/api/internal/meta" in internal_paths
    assert not any(path in public_paths for path in ("/healthz", "/readyz", "/api/internal/meta"))


async def test_signed_file_links_stay_out_of_the_access_log(
    make_client: Callable[..., Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """A `/files/byo/<token>` path is a working link for five minutes: the log keeps the prefix only (§17). The HTTP
    clients' own request lines (this test's client among them) stay out at INFO."""
    configure_logging("INFO")
    client = await make_client(make_settings(log_level="INFO"))
    capsys.readouterr()
    await client.get("/files/byo/secret-token-value")
    output = capsys.readouterr().out
    lines = [json.loads(line) for line in output.splitlines() if '"http_request"' in line]
    assert [line["path"] for line in lines] == ["/files/byo/…"]
    assert "secret-token-value" not in output


def test_the_server_banner_is_off(monkeypatch: Any) -> None:
    import uvicorn

    from docextract import cli

    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(cli, "_load_settings", make_settings)
    cli._serve("127.0.0.1", 8000, False, embedded_worker=False)
    assert calls[0]["server_header"] is False

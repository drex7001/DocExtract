"""API reference and contract (ARCHITECTURE.md §9): Scalar at `/docs` from the vendored bundle, the
public spec at `/v1/openapi.json`, and the committed `openapi/public.json` snapshot."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx

from docextract.api.docs import SCALAR_DIR, SCALAR_VERSION
from docextract.app import create_app
from docextract.middleware import CONTENT_SECURITY_POLICY
from docextract.openapi_export import public_spec

from .conftest import make_settings

ClientFactory = Callable[..., Awaitable[httpx.AsyncClient]]
REPO = Path(__file__).resolve().parents[2]


async def test_docs_page_uses_only_same_origin_scripts(make_client: ClientFactory) -> None:
    client = await make_client()
    page = await client.get("/docs")
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    assert page.headers["content-security-policy"] == CONTENT_SECURITY_POLICY  # script-src 'self', no inline
    assert "<script>" not in page.text
    assert f'src="/docs/scalar.js?v={SCALAR_VERSION}"' in page.text

    bundle = await client.get(f"/docs/scalar.js?v={SCALAR_VERSION}")
    assert bundle.status_code == 200
    assert bundle.headers["content-type"].startswith("text/javascript")
    assert "immutable" in bundle.headers["cache-control"]
    assert len(bundle.content) == (SCALAR_DIR / "standalone.js").stat().st_size

    init = await client.get("/docs/init.js")
    assert 'url: "/v1/openapi.json"' in init.text
    assert "withDefaultFonts: false" in init.text


def test_vendored_bundle_is_pinned_and_licensed() -> None:
    version = (SCALAR_DIR / "VERSION").read_text().split("\n")
    assert version[0] == f"@scalar/api-reference {SCALAR_VERSION} (MIT)"
    assert version[1].startswith("sha512-")
    assert (SCALAR_DIR / "LICENSE").read_text().startswith("MIT License")
    script = (REPO / "scripts" / "vendor-scalar.sh").read_text()
    assert f'VERSION="{SCALAR_VERSION}"' in script
    assert f'INTEGRITY="{version[1]}"' in script


async def test_runtime_spec_matches_the_committed_contract(make_client: ClientFactory) -> None:
    client = await make_client()
    served = (await client.get("/v1/openapi.json")).json()
    committed = json.loads((REPO / "openapi" / "public.json").read_text())
    assert served == committed, "openapi/public.json is stale: run `make openapi`"


def test_public_contract_shape() -> None:
    spec = public_spec(create_app(make_settings()))
    assert set(spec["paths"]) == {
        "/v1/extractions",
        "/v1/extractions/{extraction_id}",
        "/v1/extractions/{extraction_id}/approve",
        "/v1/extractions/{extraction_id}/pages/{page}",
        "/v1/templates",
        "/v1/templates/{key}",
        "/v1/usage",
    }
    assert spec["components"]["securitySchemes"]["apiKey"] == {
        "type": "http",
        "scheme": "bearer",
        "description": "An API key: `dx_live_…` or `dx_test_…`.",
    }
    assert spec["security"] == [{"apiKey": []}]
    text = json.dumps(spec)
    assert "HTTPValidationError" not in text  # validation errors are 400 invalid_request (D-019)
    upload = spec["paths"]["/v1/extractions"]["post"]
    assert set(upload["responses"]) == {
        "202",
        "400",
        "401",
        "402",
        "403",
        "404",
        "409",
        "413",
        "415",
        "422",
        "429",
        "503",
    }
    assert "multipart/form-data" in upload["requestBody"]["content"]
    assert upload["parameters"][0]["name"] == "Idempotency-Key"
    for path_item in spec["paths"].values():
        for operation in path_item.values():
            assert "400" in operation["responses"] or operation["operationId"] in {"listTemplates", "getUsage"}

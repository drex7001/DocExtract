from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from .conftest import make_settings


@pytest.fixture
def dist(tmp_path: Path) -> Path:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>DocExtract</title><div id=root></div>")
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log('app')")
    (tmp_path / "favicon.svg").write_text("<svg/>")
    return tmp_path


async def test_deep_links_serve_index_html(make_client: Callable[..., Any], dist: Path) -> None:
    client = await make_client(make_settings(frontend_dist_dir=dist))
    for path in ("/", "/documents/ext_123", "/settings/members"):
        response = await client.get(path)
        assert response.status_code == 200, path
        assert "<title>DocExtract</title>" in response.text
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-request-id"].startswith("req_")
        assert "default-src 'self'" in response.headers["content-security-policy"]


async def test_hashed_assets_are_immutable(make_client: Callable[..., Any], dist: Path) -> None:
    client = await make_client(make_settings(frontend_dist_dir=dist))
    response = await client.get("/assets/index-abc123.js")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert (await client.get("/favicon.svg")).headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("path", ["/assets/missing.js", "/v1/unknown", "/api/internal/unknown", "/api", "/files/abc"])
async def test_missing_files_and_backend_paths_are_json_404(
    make_client: Callable[..., Any], dist: Path, path: str
) -> None:
    client = await make_client(make_settings(frontend_dist_dir=dist))
    response = await client.get(path)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_path_traversal_is_not_served(
    make_client: Callable[..., Any], dist: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    secret = dist.parent / "secret.txt"
    secret.write_text("top secret")
    client = await make_client(make_settings(frontend_dist_dir=dist))
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/..%2F..%2Fsecret.txt"):
        response = await client.get(path)
        assert "top secret" not in response.text, path


async def test_non_get_methods_never_get_the_spa(make_client: Callable[..., Any], dist: Path) -> None:
    client = await make_client(make_settings(frontend_dist_dir=dist))
    response = await client.post("/documents")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_api_only_mode_without_dist(make_client: Callable[..., Any]) -> None:
    client = await make_client()  # frontend_dist_dir points nowhere
    response = await client.get("/")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"

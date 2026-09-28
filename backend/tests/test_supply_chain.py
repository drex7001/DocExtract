"""Forbidden dependencies (CLAUDE.md): PyMuPDF (AGPL, blocks ee/ licensing), LiteLLM / LLM
meta-routers (supply-chain risk, ARCHITECTURE.md §10.7), pillow-heif (bundles GPL x265, D-012),
MinIO in the Compose files (§8.2)."""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FORBIDDEN_PACKAGES = {"pymupdf", "pymupdfb", "fitz", "litellm", "pillow-heif", "pillow_heif"}


def test_lockfile_has_no_forbidden_packages() -> None:
    lock = tomllib.loads((REPO / "uv.lock").read_text())
    names = {package["name"].lower() for package in lock["package"]}
    assert names & FORBIDDEN_PACKAGES == set()


def test_compose_files_do_not_ship_minio() -> None:
    compose_files = [REPO / "compose.yaml", *sorted((REPO / "deploy").glob("docker-compose*.yml"))]
    offenders = [path.name for path in compose_files if path.exists() and "minio" in path.read_text().lower()]
    assert offenders == []

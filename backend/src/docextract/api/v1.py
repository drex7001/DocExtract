"""Public API (`/v1`, ARCHITECTURE.md §9). Endpoints land in M3; the router exists so the public
OpenAPI snapshot and its CI drift check are in place from M1."""

from __future__ import annotations

from fastapi import APIRouter

PUBLIC_PREFIX = "/v1"

router = APIRouter(prefix=PUBLIC_PREFIX)

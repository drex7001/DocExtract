"""Export the OpenAPI specs: `openapi/public.json` (public `/v1` API only — the committed contract,
diffed in CI) and `openapi/internal.json` (everything the dashboard calls; source of the generated
frontend client, D-008).

Usage: `python -m docextract.openapi_export [OUT_DIR]` (default: <repo>/openapi).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from fastapi import FastAPI
from pydantic import SecretStr

from docextract.api.spec import PUBLIC_API_VERSION, internal_spec, public_spec
from docextract.app import create_app
from docextract.config import Settings

__all__ = ["PUBLIC_API_VERSION", "internal_spec", "main", "public_spec", "write_specs"]

_REPO_DIR = Path(__file__).resolve().parents[3]


def _export_app() -> FastAPI:
    # Spec generation needs no database or secrets; placeholder settings keep it hermetic.
    settings = Settings(
        database_url="postgresql+asyncpg://openapi@localhost/openapi",
        secret_key=SecretStr("openapi-export-placeholder-secret-key"),
        encryption_master_key=SecretStr("openapi-export-placeholder-master-key"),
        log_level="WARNING",
    )
    return create_app(settings)


def write_specs(out_dir: Path) -> list[Path]:
    app = _export_app()
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, spec in (("public.json", public_spec(app)), ("internal.json", internal_spec(app))):
        path = out_dir / name
        path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
        written.append(path)
    return written


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    out_dir = Path(args[0]) if args else _REPO_DIR / "openapi"
    for path in write_specs(out_dir):
        print(f"wrote {path}")


if __name__ == "__main__":  # pragma: no cover
    main()

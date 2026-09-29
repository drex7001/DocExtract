"""The template meta-schema: JSON Schema of the definition format (Appendix B), generated from
`TemplateDefinition` and committed as `templates/template.schema.json` for editors, CI of
community templates, and the dashboard builder. `make openapi` regenerates it; a test fails on drift.

Usage: `python -m docextract.templates.metaschema [OUT_FILE]`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from docextract.config import TEMPLATES_DIR
from docextract.templates.definition import TemplateDefinition

META_SCHEMA_FILE = TEMPLATES_DIR / "template.schema.json"


def meta_schema() -> dict[str, Any]:
    schema = TemplateDefinition.model_json_schema(mode="validation")
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **schema,
    }


def render() -> str:
    return json.dumps(meta_schema(), indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> None:
    args = sys.argv[1:] if argv is None else argv
    target = Path(args[0]) if args else META_SCHEMA_FILE
    target.write_text(render())
    print(f"wrote {target}")


if __name__ == "__main__":  # pragma: no cover
    main()

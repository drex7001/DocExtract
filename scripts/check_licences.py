#!/usr/bin/env python3
"""Fail if a direct dependency is missing from docs-site/licences.md (CLAUDE.md rule: check the
licence and list it before adding a dependency). Standard library only."""

from __future__ import annotations

import json
import re
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _python_name(requirement: str) -> str:
    match = _NAME.match(requirement)
    if match is None:
        raise ValueError(f"cannot parse requirement {requirement!r}")
    return match.group(1).lower().replace("_", "-")


def direct_dependencies() -> dict[str, set[str]]:
    workspace = {"docextract", "docextract-ee"}
    backend = tomllib.loads((REPO / "backend" / "pyproject.toml").read_text())
    root = tomllib.loads((REPO / "pyproject.toml").read_text())
    python = {_python_name(r) for r in backend["project"]["dependencies"]}
    for group in root.get("dependency-groups", {}).values():
        python |= {_python_name(r) for r in group if isinstance(r, str)}
    ee_file = REPO / "ee" / "pyproject.toml"
    if ee_file.exists():
        python |= {_python_name(r) for r in tomllib.loads(ee_file.read_text())["project"]["dependencies"]}
    package = json.loads((REPO / "frontend" / "package.json").read_text())
    node = set(package.get("dependencies", {})) | set(package.get("devDependencies", {}))
    return {"python": python - workspace, "node": node}


def listed_names() -> set[str]:
    text = (REPO / "docs-site" / "licences.md").read_text()
    names: set[str] = set()
    for line in text.splitlines():
        if line.startswith("|"):
            first_cell = line.split("|")[1]
            names |= {name.lower() for name in re.findall(r"`([^`]+)`", first_cell)}
    return names


def main() -> int:
    listed = listed_names()
    missing = sorted(
        f"{ecosystem}: {name}"
        for ecosystem, names in direct_dependencies().items()
        for name in names
        if name.lower() not in listed
    )
    if missing:
        print("Direct dependencies missing from docs-site/licences.md:", *missing, sep="\n  - ")
        return 1
    print(f"licences.md lists all {sum(len(v) for v in direct_dependencies().values())} direct dependencies.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Per-package line-coverage gate (target ≥ 80 % for pipeline/, llm/, templates/, billing/, auth/,
webhooks/ — its SSRF guard is security-critical —, extractions/, where money, re-runs and retention live, the
dashboards' analytics/ and admin/ — the operator console reads across tenants —, storage/ and orgs/ — organizations'
own buckets, custom roles —, and the Enterprise plugins in ee/ — licences, SAML, SCIM).

coverage.py only supports a global threshold, so this reads `coverage.json` (pytest --cov
--cov-report=json) and checks each package. Packages with fewer than MIN_STATEMENTS statements are
reported as "not built yet" and skipped until their milestone lands. Standard library only.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

PACKAGES = (
    "pipeline",
    "llm",
    "templates",
    "billing",
    "auth",
    "webhooks",
    "extractions",
    "analytics",
    "admin",
    "storage",
    "orgs",
    "ee",
)
THRESHOLD = 80.0
MIN_STATEMENTS = 20


def main(path: str = "coverage.json") -> int:
    files = json.loads(Path(path).read_text())["files"]
    failed = False
    for package in PACKAGES:
        marker = "docextract_ee/" if package == "ee" else f"docextract/{package}/"
        statements = covered = 0
        for filename, data in files.items():
            if marker in filename.replace("\\", "/"):
                statements += data["summary"]["num_statements"]
                covered += data["summary"]["covered_lines"]
        if statements < MIN_STATEMENTS:
            print(f"  {package:<10} not built yet ({statements} statements) — skipped")
            continue
        percent = 100.0 * covered / statements
        ok = percent >= THRESHOLD
        failed |= not ok
        print(f"  {package:<10} {percent:5.1f}% of {statements} statements {'ok' if ok else f'< {THRESHOLD}%'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

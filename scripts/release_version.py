"""The release's version in every place that carries it (docs-site/ops/releasing.md).

    uv run python scripts/release_version.py check v1.2.3   # CI (release workflow): every place says 1.2.3 and the
                                                            # changelog has a "## [1.2.3]" section
    uv run python scripts/release_version.py bump 1.2.3     # set it everywhere, date the Unreleased changelog section
    uv run python scripts/release_version.py notes 1.2.3    # that version's changelog section (release notes)

Places: backend/pyproject.toml, ee/pyproject.toml, backend/src/docextract/__init__.py, frontend/package.json (+ its
lock file), the Helm chart's version and appVersion. `bump` then needs `uv lock` (the workspace packages' versions).
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9A-Za-z.-]+)?$")

PYPROJECTS = [ROOT / "backend" / "pyproject.toml", ROOT / "ee" / "pyproject.toml"]
INIT = ROOT / "backend" / "src" / "docextract" / "__init__.py"
PACKAGE = ROOT / "frontend" / "package.json"
PACKAGE_LOCK = ROOT / "frontend" / "package-lock.json"
CHART = ROOT / "deploy" / "helm" / "docextract" / "Chart.yaml"
CHANGELOG = ROOT / "CHANGELOG.md"


def current() -> dict[str, str]:
    found = {}
    for path in PYPROJECTS:
        match = re.search(r'^version = "([^"]+)"', path.read_text(), re.MULTILINE)
        found[str(path.relative_to(ROOT))] = match.group(1) if match else "?"
    match = re.search(r'^__version__ = "([^"]+)"', INIT.read_text(), re.MULTILINE)
    found[str(INIT.relative_to(ROOT))] = match.group(1) if match else "?"
    found[str(PACKAGE.relative_to(ROOT))] = json.loads(PACKAGE.read_text())["version"]
    lock = json.loads(PACKAGE_LOCK.read_text())
    found[str(PACKAGE_LOCK.relative_to(ROOT))] = lock["version"]
    chart = CHART.read_text()
    for key in ("version", "appVersion"):
        match = re.search(rf'^{key}: "?([^"\n]+)"?$', chart, re.MULTILINE)
        found[f"{CHART.relative_to(ROOT)} {key}"] = match.group(1) if match else "?"
    return found


def notes(version: str) -> str | None:
    text = CHANGELOG.read_text()
    match = re.search(rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)", text, re.MULTILINE | re.DOTALL)
    return match.group(1).strip() if match else None


def check(tag: str) -> int:
    version = tag.removeprefix("v")
    if not SEMVER.match(version):
        print(f"{tag!r} is not a semantic version tag (v1.2.3)", file=sys.stderr)
        return 1
    wrong = {place: found for place, found in current().items() if found != version}
    for place, found in wrong.items():
        print(f"{place}: {found} (the tag says {version})", file=sys.stderr)
    if notes(version) is None:
        print(f"CHANGELOG.md has no '## [{version}]' section", file=sys.stderr)
        return 1
    return 1 if wrong else 0


def bump(version: str) -> int:
    if not SEMVER.match(version):
        print(f"{version!r} is not a semantic version (1.2.3)", file=sys.stderr)
        return 1
    for path in PYPROJECTS:
        path.write_text(
            re.sub(r'^version = "[^"]+"', f'version = "{version}"', path.read_text(), count=1, flags=re.MULTILINE)
        )
    INIT.write_text(
        re.sub(r'^__version__ = "[^"]+"', f'__version__ = "{version}"', INIT.read_text(), flags=re.MULTILINE)
    )
    for path in (PACKAGE, PACKAGE_LOCK):
        data = json.loads(path.read_text())
        data["version"] = version
        if path == PACKAGE_LOCK:
            data["packages"][""]["version"] = version
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    chart = CHART.read_text()
    chart = re.sub(r"^version: .*$", f"version: {version}", chart, count=1, flags=re.MULTILINE)
    chart = re.sub(r"^appVersion: .*$", f'appVersion: "{version}"', chart, count=1, flags=re.MULTILINE)
    CHART.write_text(chart)
    changelog = CHANGELOG.read_text()
    if f"## [{version}]" not in changelog:
        today = dt.datetime.now(dt.UTC).date().isoformat()
        changelog = changelog.replace("## [Unreleased]", f"## [Unreleased]\n\n## [{version}] - {today}", 1)
        CHANGELOG.write_text(changelog)
    print(f"version {version} everywhere; now run `uv lock` and review CHANGELOG.md")
    return 0


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("check", "bump", "notes"):
        print(__doc__, file=sys.stderr)
        return 2
    command, value = sys.argv[1:]
    if command == "check":
        return check(value)
    if command == "bump":
        return bump(value)
    section = notes(value.removeprefix("v"))
    if section is None:
        print(f"no changelog section for {value}", file=sys.stderr)
        return 1
    print(section)
    return 0


if __name__ == "__main__":
    sys.exit(main())

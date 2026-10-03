"""Alerts and runbooks stay in step (M11): every alert queries metrics that exist and links to a runbook section that
exists, the Helm chart ships the same rules, and the runbooks' relative links resolve."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from docextract.observability.metrics import REGISTRY

ROOT = Path(__file__).resolve().parents[2]
ALERTS = ROOT / "deploy" / "prometheus" / "alerts.yml"
CHART_ALERTS = ROOT / "deploy" / "helm" / "docextract" / "files" / "prometheus-alerts.yml"
OPS = ROOT / "docs-site" / "ops"
REPO_URL = "https://github.com/drex7001/DocExtract/blob/master/"


def _slug(heading: str) -> str:
    """GitHub's heading anchors: lower-case, punctuation dropped, spaces to hyphens."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _anchors(path: Path) -> set[str]:
    return {_slug(match) for match in re.findall(r"^#{1,6} (.+)$", path.read_text(), re.MULTILINE)}


def _resolves(target: Path, anchor: str | None) -> bool:
    return target.is_file() and (not anchor or anchor in _anchors(target))


def _rules() -> list[dict[str, object]]:
    document = yaml.safe_load(ALERTS.read_text())
    return [rule for group in document["groups"] for rule in group["rules"]]


def test_alerts_query_only_metrics_that_exist() -> None:
    exported = set()
    for collector in REGISTRY._collector_to_names:
        for metric in collector.describe():
            exported |= {metric.name, metric.name + "_total"}
    queried = {
        re.sub(r"_(bucket|sum|count)$", "", name)
        for rule in _rules()
        for name in re.findall(r"docextract_\w+", str(rule["expr"]))
    }
    assert queried
    assert queried - exported == set(), f"alerts query unknown metrics: {sorted(queried - exported)}"


def test_every_alert_has_a_severity_and_a_runbook_section_that_exists() -> None:
    for rule in _rules():
        labels, annotations = rule["labels"], rule["annotations"]
        assert isinstance(labels, dict)
        assert labels["severity"] in ("page", "ticket"), rule["alert"]
        assert isinstance(annotations, dict)
        url = str(annotations["runbook_url"])
        assert url.startswith(REPO_URL), url
        parts = urlsplit(url.removeprefix(REPO_URL))
        assert _resolves(ROOT / parts.path, parts.fragment), f"{rule['alert']}: {url} doesn't resolve"


def test_the_chart_ships_the_same_rules() -> None:
    assert CHART_ALERTS.read_text() == ALERTS.read_text(), "copy deploy/prometheus/alerts.yml into the chart's files/"


def test_terraform_alarms_link_to_runbook_sections_that_exist() -> None:
    links = re.findall(
        r"\$\{local\.runbooks\}/([\w./-]+)(?:#([\w-]+))?", (ROOT / "deploy/terraform/aws/monitoring.tf").read_text()
    )
    assert links
    for path, anchor in links:
        assert _resolves(OPS / path, anchor), f"monitoring.tf links to {path}#{anchor}"


def test_the_runbooks_relative_links_resolve() -> None:
    for page in [*OPS.glob("*.md"), ROOT / "docs-site" / "subprocessors.md"]:
        for target in re.findall(r"\]\(([^)\s]+)\)", page.read_text()):
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            parts = urlsplit(target)
            resolved = (page.parent / parts.path).resolve() if parts.path else page
            if resolved.is_dir():
                continue
            assert _resolves(resolved, parts.fragment), f"{page.relative_to(ROOT)}: broken link {target}"

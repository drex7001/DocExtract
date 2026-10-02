from __future__ import annotations

import ast
import importlib.util
from datetime import UTC, datetime
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from docextract import edition, plugins
from docextract.edition import Licence
from docextract.plugins import PluginLoadError, PluginRegistry, load_plugins

from .conftest import make_settings

CORE_SRC = Path(__file__).resolve().parents[1] / "src" / "docextract"
EE_INSTALLED = importlib.util.find_spec("docextract_ee") is not None


def test_installed_plugins_are_discovered() -> None:
    registry = load_plugins(make_settings())
    # With ee/ present the entry point loads; the community build (ee/ deleted) has none.
    assert registry.loaded == (["ee"] if EE_INSTALLED else [])
    assert registry.edition == "community"  # no licence key → community, even with ee installed


def test_broken_plugin_fails_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = EntryPoint(name="broken", value="docextract_missing_module:register", group=plugins.ENTRY_POINT_GROUP)
    monkeypatch.setattr(plugins, "entry_points", lambda group: [broken])
    with pytest.raises(PluginLoadError, match="broken"):
        load_plugins(make_settings())


def test_registry_extension_points() -> None:
    registry = PluginRegistry(settings=make_settings())

    async def extra_check(ctx: object) -> object:
        return ctx

    registry.add_doctor_check(extra_check)  # type: ignore[arg-type]
    assert registry.doctor_checks == [extra_check]
    assert registry.edition == "community"
    licence = Licence(
        licence_id="lic_1",
        licensee="Acme",
        seats=None,
        features=frozenset({"sso"}),
        issued_at=datetime(2026, 1, 1, tzinfo=UTC),
        expires_at=None,
        key_id="k",
    )
    registry.set_ee(licence=licence, licence_error=None)
    assert registry.edition == "enterprise"
    assert registry.edition_info.ee_features() == {"sso"}
    registry.add_migrations(Path("/plugin/versions"))
    assert registry.migration_locations == [Path("/plugin/versions")]


def test_lookups_leave_the_process_edition_alone() -> None:
    edition.set_current(edition.EditionInfo(deployment_mode="cloud", ee_installed=True))
    try:
        load_plugins(make_settings(), publish_edition=False)
        assert edition.current().edition() == "cloud"
        load_plugins(make_settings())
        assert edition.current().edition() == "community"
    finally:
        edition.set_current(edition.COMMUNITY)


def test_core_never_imports_ee() -> None:
    offenders = []
    for path in CORE_SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            offenders += [f"{path}:{node.lineno}" for name in names if name.split(".")[0] == "docextract_ee"]
    assert offenders == []

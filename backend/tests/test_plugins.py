from __future__ import annotations

import ast
import importlib.util
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from docextract import plugins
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
    registry.enterprise_licensed = True
    assert registry.edition == "enterprise"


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

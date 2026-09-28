from __future__ import annotations

from pydantic import SecretStr

from docextract.config import Settings
from docextract.plugins import PluginRegistry, load_plugins
from docextract_ee.plugin import register


def _settings() -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://app:x@localhost/db",
        secret_key=SecretStr("ee-test-secret-key-0123456789abcdef"),
        encryption_master_key=SecretStr("ee-test-master-key-0123456789abcdef"),
    )


def test_ee_registers_through_the_entry_point() -> None:
    registry = load_plugins(_settings())
    assert "ee" in registry.loaded


def test_register_without_licence_keeps_community_edition() -> None:
    registry = PluginRegistry(settings=_settings())
    register(registry)
    assert registry.edition == "community"

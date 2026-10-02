"""Plugin loading. `ee/` (and any other extension package) registers implementations through the
`docextract.plugins` entry-point group; core never imports `docextract_ee` (ARCHITECTURE.md §4).

Each entry point is a callable `register(registry: PluginRegistry) -> None`. Extension points: doctor
checks, billing providers (`DOCEXTRACT_BILLING_PROVIDER=<name>`, M8), extra HTTP routes (a provider's checkout
page, SAML, SCIM), dashboard routes under `/api/internal` (CSRF-protected like core's), Alembic version locations
(the plugin's own migration branch, D-018), model modules (so `Base.metadata` knows the plugin's tables) and the
edition: `set_ee(...)` reports the verified licence (`docextract.edition`).
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from pathlib import Path
from typing import TYPE_CHECKING

from docextract import edition
from docextract.config import Settings
from docextract.edition import Edition, EditionInfo, Licence

if TYPE_CHECKING:
    from fastapi import APIRouter

    from docextract.auth.guards import LoginGuard
    from docextract.billing.provider import BillingProvider
    from docextract.doctor import CheckResult, DoctorContext

ENTRY_POINT_GROUP = "docextract.plugins"

__all__ = ["Edition", "PluginLoadError", "PluginRegistry", "load_plugins"]

DoctorCheck = Callable[["DoctorContext"], Awaitable["CheckResult"]]
BillingProviderFactory = Callable[[Settings], "BillingProvider"]


class PluginLoadError(RuntimeError):
    pass


@dataclass
class PluginRegistry:
    settings: Settings
    loaded: list[str] = field(default_factory=list)
    doctor_checks: list[DoctorCheck] = field(default_factory=list)
    billing_providers: dict[str, BillingProviderFactory] = field(default_factory=dict)
    routers: list[APIRouter] = field(default_factory=list)
    # Included under `/api/internal` (session + CSRF), exported to openapi/internal.json.
    internal_routers: list[APIRouter] = field(default_factory=list)
    migration_locations: list[Path] = field(default_factory=list)
    model_modules: list[str] = field(default_factory=list)
    login_guards: list[LoginGuard] = field(default_factory=list)
    ee_installed: bool = False
    licence: Licence | None = None
    licence_error: str | None = None

    def add_doctor_check(self, check: DoctorCheck) -> None:
        self.doctor_checks.append(check)

    def add_billing_provider(self, name: str, factory: BillingProviderFactory) -> None:
        self.billing_providers[name] = factory

    def add_router(self, router: APIRouter) -> None:
        self.routers.append(router)

    def add_internal_router(self, router: APIRouter) -> None:
        self.internal_routers.append(router)

    def add_login_guard(self, guard: LoginGuard) -> None:
        """Called after a password or OIDC sign-in's credentials checked out; may refuse it (enforced SSO)."""
        self.login_guards.append(guard)

    def add_migrations(self, location: Path) -> None:
        """An Alembic versions directory with the plugin's own branch (its first revision `depends_on` core)."""
        self.migration_locations.append(location)

    def add_models(self, module: str) -> None:
        """A module defining SQLAlchemy models on `docextract.db.base.Base` (imported at once)."""
        importlib.import_module(module)
        self.model_modules.append(module)

    def set_ee(self, *, licence: Licence | None, licence_error: str | None) -> None:
        self.ee_installed = True
        self.licence = licence
        self.licence_error = licence_error

    @property
    def edition_info(self) -> EditionInfo:
        return EditionInfo(
            deployment_mode=self.settings.deployment_mode,
            ee_installed=self.ee_installed,
            licence=self.licence,
            licence_error=self.licence_error,
        )

    @property
    def edition(self) -> Edition:
        return self.edition_info.edition()

    def startup_warnings(self) -> list[str]:
        info = self.edition_info
        state = info.licence_state()
        if state == "invalid":
            return [f"DOCEXTRACT_LICENSE_KEY was rejected ({info.licence_error}); running as the community edition."]
        if state in ("grace", "expired") and info.licence is not None and info.licence.expires_at is not None:
            return [f"The Enterprise licence expired on {info.licence.expires_at:%Y-%m-%d} ({state})."]
        return []


def load_plugins(settings: Settings, *, publish_edition: bool = True) -> PluginRegistry:
    """Load every installed plugin. A broken plugin fails startup loudly rather than silently
    degrading (Cloud depends on `ee/` being active). `publish_edition=False` for lookups that must not change the
    process's edition (`docextract.edition`), such as reading the migration locations."""
    registry = PluginRegistry(settings=settings)
    for entry_point in sorted(entry_points(group=ENTRY_POINT_GROUP), key=lambda ep: ep.name):
        try:
            register = entry_point.load()
            register(registry)
        except Exception as exc:
            raise PluginLoadError(f"plugin {entry_point.name!r} ({entry_point.value}) failed to load: {exc}") from exc
        registry.loaded.append(entry_point.name)
    if publish_edition:
        edition.set_current(registry.edition_info)
    return registry

"""Plugin loading. `ee/` (and any other extension package) registers implementations through the
`docextract.plugins` entry-point group; core never imports `docextract_ee` (ARCHITECTURE.md §4).

Each entry point is a callable `register(registry: PluginRegistry) -> None`. Extension points: doctor
checks, billing providers (`DOCEXTRACT_BILLING_PROVIDER=<name>`, M8) and extra HTTP routes (a provider's
checkout page); SSO joins in M10.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib.metadata import entry_points
from typing import TYPE_CHECKING, Literal

from docextract.config import Settings

if TYPE_CHECKING:
    from fastapi import APIRouter

    from docextract.billing.provider import BillingProvider
    from docextract.doctor import CheckResult, DoctorContext

ENTRY_POINT_GROUP = "docextract.plugins"

Edition = Literal["community", "enterprise", "cloud"]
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
    # Set by the ee plugin once a valid licence key is verified (M10).
    enterprise_licensed: bool = False

    def add_doctor_check(self, check: DoctorCheck) -> None:
        self.doctor_checks.append(check)

    def add_billing_provider(self, name: str, factory: BillingProviderFactory) -> None:
        self.billing_providers[name] = factory

    def add_router(self, router: APIRouter) -> None:
        self.routers.append(router)

    @property
    def edition(self) -> Edition:
        if self.settings.deployment_mode == "cloud":
            return "cloud"
        return "enterprise" if self.enterprise_licensed else "community"


def load_plugins(settings: Settings) -> PluginRegistry:
    """Load every installed plugin. A broken plugin fails startup loudly rather than silently
    degrading (Cloud depends on `ee/` being active)."""
    registry = PluginRegistry(settings=settings)
    for entry_point in sorted(entry_points(group=ENTRY_POINT_GROUP), key=lambda ep: ep.name):
        try:
            register = entry_point.load()
            register(registry)
        except Exception as exc:
            raise PluginLoadError(f"plugin {entry_point.name!r} ({entry_point.value}) failed to load: {exc}") from exc
        registry.loaded.append(entry_point.name)
    return registry

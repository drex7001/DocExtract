"""Which edition this process runs as and which `ee/` features are on (ARCHITECTURE.md §1.1, §19; D-018, D-041).

- **community**: no licence (or `ee/` not installed). Every core feature, none of the `ee/` ones.
- **enterprise**: self-hosted with a valid Enterprise licence (`DOCEXTRACT_LICENSE_KEY`, Ed25519-signed and
  verified offline by `ee/licensing`). The licence names the `ee/` features it unlocks. Its seat count and expiry only
  warn; 14 days after expiry (the grace period) the `ee/` features switch off and core keeps working.
- **cloud**: `DOCEXTRACT_DEPLOYMENT_MODE=cloud` with `ee/` installed; plans decide per organization (§14.3).

Core never imports `docextract_ee`: the ee plugin verifies the licence and reports it through
`PluginRegistry.set_ee(...)`; `load_plugins` publishes the result here so every check (`billing.entitlements`) can
ask without a registry at hand.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from docextract import clock

# Features only `ee/` implements. Plans may list them too (Enterprise); without `ee/` they are never on.
EE_FEATURES: tuple[str, ...] = ("sso", "scim", "audit_export", "custom_roles")
GRACE_PERIOD = timedelta(days=14)

Edition = Literal["community", "enterprise", "cloud"]
LicenceState = Literal["none", "valid", "grace", "expired", "invalid"]


@dataclass(frozen=True)
class Licence:
    """A verified Enterprise licence (the signature checked out against a trusted key)."""

    licence_id: str
    licensee: str
    seats: int | None  # None: unlimited
    features: frozenset[str]
    issued_at: datetime
    expires_at: datetime | None  # None: perpetual
    key_id: str

    def state(self, now: datetime) -> LicenceState:
        if self.expires_at is None or now < self.expires_at:
            return "valid"
        return "grace" if now < self.expires_at + GRACE_PERIOD else "expired"

    def grace_ends_at(self) -> datetime | None:
        return None if self.expires_at is None else self.expires_at + GRACE_PERIOD


@dataclass(frozen=True)
class EditionInfo:
    deployment_mode: Literal["selfhost", "cloud"] = "selfhost"
    ee_installed: bool = False
    licence: Licence | None = None
    # Why the configured licence key was rejected (bad signature, unknown key, malformed); None when fine or unset.
    licence_error: str | None = None
    extra: dict[str, str] = field(default_factory=dict)

    def licence_state(self, now: datetime | None = None) -> LicenceState:
        if self.licence_error is not None:
            return "invalid"
        if self.licence is None:
            return "none"
        return self.licence.state(now or clock.utcnow())

    def ee_features(self, now: datetime | None = None) -> frozenset[str]:
        if not self.ee_installed:
            return frozenset()
        if self.deployment_mode == "cloud":
            return frozenset(EE_FEATURES)
        if self.licence is not None and self.licence_state(now) in ("valid", "grace"):
            return self.licence.features & frozenset(EE_FEATURES)
        return frozenset()

    def edition(self, now: datetime | None = None) -> Edition:
        if self.deployment_mode == "cloud":
            return "cloud"
        return "enterprise" if self.ee_features(now) else "community"


COMMUNITY = EditionInfo()
_current: EditionInfo = COMMUNITY


def current() -> EditionInfo:
    return _current


def set_current(info: EditionInfo) -> None:
    global _current
    _current = info


def ee_feature_enabled(feature: str, now: datetime | None = None) -> bool:
    return feature in _current.ee_features(now)

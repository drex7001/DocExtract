"""Editions (D-018, D-041): which `ee/` features are on — none without ee/ or a licence, all in cloud mode, the
licence's own list self-hosted — and the licence's life cycle: valid, 14 days of grace after expiry, then off."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from docextract.edition import EE_FEATURES, GRACE_PERIOD, EditionInfo, Licence

NOW = datetime(2026, 10, 2, 12, tzinfo=UTC)


def _licence(*, expires_at: datetime | None, features: frozenset[str] = frozenset(EE_FEATURES)) -> Licence:
    return Licence(
        licence_id="lic_test",
        licensee="Acme Corp",
        seats=10,
        features=features,
        issued_at=NOW - timedelta(days=365),
        expires_at=expires_at,
        key_id="test",
    )


def test_community_has_no_ee_features() -> None:
    assert EditionInfo().ee_features(NOW) == frozenset()
    assert EditionInfo().edition(NOW) == "community"
    # A licence without ee/ installed does nothing (the community build can't verify one anyway).
    info = EditionInfo(licence=_licence(expires_at=None))
    assert info.ee_features(NOW) == frozenset()


def test_cloud_mode_has_every_ee_feature_with_ee_installed() -> None:
    assert EditionInfo(deployment_mode="cloud", ee_installed=True).ee_features(NOW) == frozenset(EE_FEATURES)
    assert EditionInfo(deployment_mode="cloud").ee_features(NOW) == frozenset()
    assert EditionInfo(deployment_mode="cloud").edition(NOW) == "cloud"


def test_licence_names_its_features() -> None:
    info = EditionInfo(ee_installed=True, licence=_licence(expires_at=None, features=frozenset({"sso", "scim"})))
    assert info.ee_features(NOW) == {"sso", "scim"}
    assert info.edition(NOW) == "enterprise"
    assert info.licence_state(NOW) == "valid"


def test_expiry_then_grace_then_off() -> None:
    expires = NOW + timedelta(days=1)
    info = EditionInfo(ee_installed=True, licence=_licence(expires_at=expires))
    assert info.licence_state(NOW) == "valid"
    assert info.licence_state(expires) == "grace"
    assert info.ee_features(expires + GRACE_PERIOD - timedelta(seconds=1)) == frozenset(EE_FEATURES)
    assert info.licence_state(expires + GRACE_PERIOD) == "expired"
    assert info.ee_features(expires + GRACE_PERIOD) == frozenset()
    assert info.edition(expires + GRACE_PERIOD) == "community"


def test_rejected_licence_is_invalid() -> None:
    info = EditionInfo(ee_installed=True, licence_error="bad signature")
    assert info.licence_state(NOW) == "invalid"
    assert info.ee_features(NOW) == frozenset()

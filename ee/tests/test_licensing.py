"""Enterprise licence keys (§19, D-041): Ed25519 signatures verified offline against the trusted keys, rejected when
tampered with, truncated or signed by an unknown key; features limited to what ee/ implements; the status report
warns about seats and expiry; the maintainers' tool round-trips; the plugin activates the edition."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import SecretStr

from docextract.config import Settings
from docextract.edition import EE_FEATURES, EditionInfo
from docextract.plugins import PluginRegistry
from docextract_ee.licensing import keys
from docextract_ee.licensing.__main__ import main as licence_tool
from docextract_ee.licensing.status import report
from docextract_ee.licensing.token import LicenceError, decode_unverified, issue, key_id, verify
from docextract_ee.plugin import register

NOW = datetime(2026, 10, 2, 12, tzinfo=UTC)
KEY = Ed25519PrivateKey.generate()
OTHER = Ed25519PrivateKey.generate()


def _trusted(*private_keys: Ed25519PrivateKey) -> dict[str, object]:
    return {key_id(k.public_key()): k.public_key() for k in private_keys}


def _token(key: Ed25519PrivateKey = KEY, **overrides: object) -> str:
    values: dict[str, object] = {
        "licence_id": "lic_test",
        "licensee": "Acme Corp",
        "seats": 25,
        "features": EE_FEATURES,
        "issued_at": NOW,
        "expires_at": NOW + timedelta(days=365),
    }
    values.update(overrides)
    return issue(key, **values)  # type: ignore[arg-type]


def test_round_trip() -> None:
    licence = verify(_token(), _trusted(KEY))  # type: ignore[arg-type]
    assert licence.licensee == "Acme Corp"
    assert licence.seats == 25
    assert licence.features == frozenset(EE_FEATURES)
    assert licence.expires_at == NOW + timedelta(days=365)
    assert licence.key_id == key_id(KEY.public_key())


def test_perpetual_unlimited_subset() -> None:
    licence = verify(_token(seats=None, expires_at=None, features=["sso"]), _trusted(KEY))  # type: ignore[arg-type]
    assert licence.seats is None
    assert licence.expires_at is None
    assert licence.features == {"sso"}


def test_unknown_signing_key_is_rejected() -> None:
    with pytest.raises(LicenceError, match="unknown key"):
        verify(_token(OTHER), _trusted(KEY))  # type: ignore[arg-type]


def test_tampered_payload_is_rejected() -> None:
    prefix, payload, signature = _token().split(".")
    data = decode_unverified(_token())
    data["seats"] = 100_000
    forged = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    with pytest.raises(LicenceError, match="does not verify"):
        verify(f"{prefix}.{forged}.{signature}", _trusted(KEY))  # type: ignore[arg-type]
    with pytest.raises(LicenceError, match="does not verify"):
        verify(f"{prefix}.{payload}.{signature[:-4]}AAAA", _trusted(KEY))  # type: ignore[arg-type]


def test_another_keys_signature_under_a_trusted_kid_is_rejected() -> None:
    """A payload naming the trusted key id but signed with another key."""
    data = decode_unverified(_token())
    body = base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()
    signature = base64.urlsafe_b64encode(OTHER.sign(f"dxl1.{body}".encode())).rstrip(b"=").decode()
    with pytest.raises(LicenceError, match="does not verify"):
        verify(f"dxl1.{body}.{signature}", _trusted(KEY))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("token", "message"),
    [
        ("not-a-licence", "not a DocExtract licence"),
        ("dxl1.%%%.abc", "base64url"),
        ("dxl1.bm90IGpzb24.abc", "not JSON"),
        ("dxl1." + "A" * 5000 + ".x", "too long"),
    ],
)
def test_malformed_keys(token: str, message: str) -> None:
    with pytest.raises(LicenceError, match=message):
        verify(token, _trusted(KEY))  # type: ignore[arg-type]


def test_unknown_features_cannot_be_issued() -> None:
    with pytest.raises(LicenceError, match="unknown feature"):
        _token(features=["sso", "telepathy"])


def test_report_warns_about_seats_expiry_and_grace() -> None:
    licence = verify(_token(seats=5, expires_at=NOW + timedelta(days=10)), _trusted(KEY))  # type: ignore[arg-type]
    info = EditionInfo(ee_installed=True, licence=licence)
    result = report(info, used=7, now=NOW)
    assert result.state == "valid"
    assert any("expires on" in w for w in result.warnings)
    assert any("7 users" in w and "5 seats" in w for w in result.warnings)
    in_grace = report(info, used=3, now=NOW + timedelta(days=11))
    assert in_grace.state == "grace"
    assert "switch off" in in_grace.warnings[0]
    expired = report(info, used=3, now=NOW + timedelta(days=30))
    assert expired.state == "expired"
    assert report(EditionInfo(ee_installed=True, licence_error="bad"), None).state == "invalid"


def _settings(licence: str | None) -> Settings:
    return Settings(
        database_url="postgresql+asyncpg://app:x@localhost/db",
        secret_key=SecretStr("ee-test-secret-key-0123456789abcdef"),
        encryption_master_key=SecretStr("ee-test-master-key-0123456789abcdef"),
        license_key=SecretStr(licence) if licence else None,
    )


def test_plugin_activates_the_enterprise_edition(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    monkeypatch.setattr(keys, "TRUSTED_PUBLIC_KEYS", {key_id(KEY.public_key()): base64.b64encode(raw).decode()})
    registry = PluginRegistry(settings=_settings(_token(expires_at=None, features=["sso", "scim"])))
    register(registry)
    assert registry.edition == "enterprise"
    assert registry.edition_info.ee_features() == {"sso", "scim"}

    rejected = PluginRegistry(settings=_settings(_token(OTHER)))
    register(rejected)
    assert rejected.edition == "community"
    assert rejected.licence_error is not None
    assert "unknown key" in rejected.licence_error


def test_shipped_trusted_keys_parse() -> None:
    assert keys.trusted_keys()  # the production public key(s) are valid Ed25519 keys


def test_tool_keygen_issue_inspect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runner = CliRunner()
    generated = runner.invoke(licence_tool, ["keygen", "--out", str(tmp_path / "keys")])
    assert generated.exit_code == 0, generated.output
    pem = next((tmp_path / "keys").glob("*.pem"))
    assert pem.stat().st_mode & 0o777 == 0o600
    trusted_line = generated.output.strip().splitlines()[-1].strip().rstrip(",")
    kid, public = (part.strip().strip('"') for part in trusted_line.split(":", 1))

    issued = runner.invoke(
        licence_tool,
        [
            "issue",
            "--key",
            str(pem),
            "--licensee",
            "Acme",
            "--seats",
            "3",
            "--expires",
            "2030-01-31",
            "--feature",
            "sso",
        ],
    )
    assert issued.exit_code == 0, issued.output
    token = issued.output.strip()
    assert decode_unverified(token)["exp"] == "2030-01-31T23:59:59Z"

    untrusted = runner.invoke(licence_tool, ["inspect", token])
    assert untrusted.exit_code == 1
    monkeypatch.setattr(keys, "TRUSTED_PUBLIC_KEYS", {kid: public})
    trusted = runner.invoke(licence_tool, ["inspect", token])
    assert trusted.exit_code == 0, trusted.output
    assert "valid: signed by a trusted key" in trusted.output

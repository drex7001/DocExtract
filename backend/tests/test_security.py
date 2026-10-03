"""Envelope encryption (§17) and signed/random tokens."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from docextract import clock
from docextract.security.envelope import HEADER_LEN, DecryptionError, Keyring, kid_of
from docextract.security.tokens import BadSignatureError, Signer, random_token, token_hash

from .conftest import make_settings

KEY_A = "a" * 64
KEY_B = "b" * 64


def test_round_trip_and_fresh_data_key_per_value() -> None:
    keyring = Keyring(KEY_A)
    first = keyring.encrypt(b"JBSWY3DPEHPK3PXP", context="users.totp_secret:1")
    second = keyring.encrypt(b"JBSWY3DPEHPK3PXP", context="users.totp_secret:1")
    assert first != second  # random DEK + nonces
    assert keyring.decrypt(first, context="users.totp_secret:1") == b"JBSWY3DPEHPK3PXP"
    assert b"JBSWY3DP" not in first
    assert len(first) == HEADER_LEN + len(b"JBSWY3DPEHPK3PXP") + 16


def test_context_binding_prevents_swapping_ciphertexts_between_rows() -> None:
    keyring = Keyring(KEY_A)
    blob = keyring.encrypt(b"secret", context="users.totp_secret:alice")
    with pytest.raises(DecryptionError, match="context"):
        keyring.decrypt(blob, context="users.totp_secret:mallory")


@pytest.mark.parametrize("position", [0, 5, 30, HEADER_LEN - 3, HEADER_LEN + 2])
def test_tampering_anywhere_is_detected(position: int) -> None:
    keyring = Keyring(KEY_A)
    blob = bytearray(keyring.encrypt(b"secret", context="c"))
    blob[position] ^= 0x01
    with pytest.raises(DecryptionError):
        keyring.decrypt(bytes(blob), context="c")


def test_unknown_master_key_is_reported_with_the_fix() -> None:
    blob = Keyring(KEY_A).encrypt(b"secret", context="c")
    with pytest.raises(DecryptionError, match="DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS"):
        Keyring(KEY_B).decrypt(blob, context="c")


def test_rotation_rewraps_only_the_data_key() -> None:
    old = Keyring(KEY_A)
    blob = old.encrypt(b"secret", context="c")
    rotated = Keyring(KEY_B, [KEY_A])
    assert rotated.decrypt(blob, context="c") == b"secret"  # old values still readable

    rewrapped = rotated.rewrap(blob, context="c")
    assert rewrapped is not None
    assert kid_of(rewrapped) == rotated.current_kid != kid_of(blob)
    assert rewrapped[HEADER_LEN - 12 :] == blob[HEADER_LEN - 12 :]  # value ciphertext untouched
    assert Keyring(KEY_B).decrypt(rewrapped, context="c") == b"secret"  # old key no longer needed
    assert rotated.rewrap(rewrapped, context="c") is None


def test_keyring_from_settings_reads_previous_keys() -> None:
    settings = make_settings(
        encryption_master_key=SecretStr(KEY_B), encryption_previous_keys=SecretStr(f"{KEY_A}, {'c' * 40}")
    )
    blob = Keyring(KEY_A).encrypt(b"x", context="c")
    assert Keyring.from_settings(settings).decrypt(blob, context="c") == b"x"


def test_random_tokens_and_hashes() -> None:
    token = random_token()
    assert len(token) >= 43
    assert token != random_token()
    assert token_hash(token) == token_hash(token)
    assert len(token_hash(token)) == 32


def test_signed_payload_round_trip_expiry_and_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    now = datetime(2026, 9, 28, 12, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "utcnow", lambda: now)
    signer = Signer("s" * 40, "oidc-state")
    token = signer.sign({"state": "abc"}, timedelta(minutes=10))
    assert signer.unsign(token) == {"state": "abc"}

    with pytest.raises(BadSignatureError):
        Signer("s" * 40, "mfa").unsign(token)  # other purpose
    with pytest.raises(BadSignatureError):
        Signer("t" * 40, "oidc-state").unsign(token)  # other secret
    with pytest.raises(BadSignatureError):
        signer.unsign(token[:-2] + ("A" if token[-2] != "A" else "B") + token[-1])
    with pytest.raises(BadSignatureError):
        signer.unsign("garbage")

    monkeypatch.setattr(clock, "utcnow", lambda: now + timedelta(minutes=11))
    with pytest.raises(BadSignatureError, match="expired"):
        signer.unsign(token)

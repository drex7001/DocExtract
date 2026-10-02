"""Envelope encryption for secrets at rest (ARCHITECTURE.md §17): TOTP secrets, webhook secrets, BYO LLM keys and
BYO storage credentials.

Every value gets its own random 256-bit data key (DEK). The value is encrypted with AES-256-GCM under
the DEK, bound to a caller-supplied context (e.g. `users.totp_secret:<user id>`) so ciphertexts can't
be swapped between rows. The DEK is wrapped with AES-256-GCM under the key-encryption key (KEK)
derived from `ENCRYPTION_MASTER_KEY`. Rotation re-wraps only the DEK (`docextract rotate-keys`).

Blob layout (bytes): version(1) | kid(8) | wrap_nonce(12) | wrapped_dek(48) | nonce(12) | ciphertext+tag
`kid` identifies the KEK, so values wrapped by a previous master key are found and re-wrapped.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from docextract.config import Settings
from docextract.security.tokens import derive_key

VERSION = 1
KID_LEN = 8
NONCE_LEN = 12
WRAPPED_DEK_LEN = 32 + 16
HEADER_LEN = 1 + KID_LEN + NONCE_LEN + WRAPPED_DEK_LEN + NONCE_LEN


class DecryptionError(ValueError):
    """Unknown key, wrong context, corrupted or tampered ciphertext."""


@dataclass(frozen=True)
class EncryptedColumn:
    """A column holding envelope-encrypted blobs; `docextract rotate-keys` re-wraps every entry."""

    table: str
    column: str


ENCRYPTED_COLUMNS: tuple[EncryptedColumn, ...] = (
    EncryptedColumn("users", "totp_secret_enc"),
    EncryptedColumn("webhook_endpoints", "secret_enc"),
    EncryptedColumn("webhook_endpoints", "previous_secret_enc"),
    EncryptedColumn("storage_configs", "options_enc"),
    EncryptedColumn("llm_credentials", "api_key_enc"),
)


def _kek_from_secret(secret: str) -> bytes:
    return derive_key(secret.strip(), "envelope/kek")


def _kid(kek: bytes) -> bytes:
    return hashlib.sha256(b"docextract/envelope/kid" + kek).digest()[:KID_LEN]


def kid_of(blob: bytes) -> bytes:
    if len(blob) < HEADER_LEN + 16 or blob[0] != VERSION:
        raise DecryptionError("not an envelope-encrypted value")
    return blob[1 : 1 + KID_LEN]


class Keyring:
    def __init__(self, current_secret: str, previous_secrets: list[str] | None = None) -> None:
        current = _kek_from_secret(current_secret)
        self.current_kid = _kid(current)
        self._keks: dict[bytes, bytes] = {self.current_kid: current}
        for secret in previous_secrets or []:
            kek = _kek_from_secret(secret)
            self._keks.setdefault(_kid(kek), kek)

    @classmethod
    def from_settings(cls, settings: Settings) -> Keyring:
        previous = settings.encryption_previous_keys
        return cls(
            settings.encryption_master_key.get_secret_value(),
            [key for key in previous.get_secret_value().split(",") if key.strip()] if previous else [],
        )

    def knows(self, kid: bytes) -> bool:
        return kid in self._keks

    def encrypt(self, plaintext: bytes, *, context: str) -> bytes:
        dek = AESGCM.generate_key(bit_length=256)
        nonce = os.urandom(NONCE_LEN)
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext, self._data_aad(context))
        return self._wrap(self.current_kid, dek) + nonce + ciphertext

    def decrypt(self, blob: bytes, *, context: str) -> bytes:
        dek = self._unwrap(blob)
        nonce = blob[HEADER_LEN - NONCE_LEN : HEADER_LEN]
        try:
            return AESGCM(dek).decrypt(nonce, blob[HEADER_LEN:], self._data_aad(context))
        except InvalidTag as exc:
            raise DecryptionError("ciphertext does not match its context or was tampered with") from exc

    def rewrap(self, blob: bytes) -> bytes | None:
        """Re-wrap the data key under the current KEK; None if it already is. The encrypted value
        itself is untouched (no context needed)."""
        if kid_of(blob) == self.current_kid:
            return None
        dek = self._unwrap(blob)
        return self._wrap(self.current_kid, dek) + blob[HEADER_LEN - NONCE_LEN :]

    def _wrap(self, kid: bytes, dek: bytes) -> bytes:
        header = bytes([VERSION]) + kid
        wrap_nonce = os.urandom(NONCE_LEN)
        return header + wrap_nonce + AESGCM(self._keks[kid]).encrypt(wrap_nonce, dek, header)

    def _unwrap(self, blob: bytes) -> bytes:
        kid = kid_of(blob)
        kek = self._keks.get(kid)
        if kek is None:
            raise DecryptionError(
                f"value was encrypted with an unknown master key (kid {kid.hex()}); "
                "add the old key to DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS"
            )
        header = blob[: 1 + KID_LEN]
        wrap_nonce = blob[1 + KID_LEN : 1 + KID_LEN + NONCE_LEN]
        wrapped = blob[1 + KID_LEN + NONCE_LEN : HEADER_LEN - NONCE_LEN]
        try:
            return AESGCM(kek).decrypt(wrap_nonce, wrapped, header)
        except InvalidTag as exc:
            raise DecryptionError("wrapped data key was tampered with") from exc

    @staticmethod
    def _data_aad(context: str) -> bytes:
        return bytes([VERSION]) + b"|" + context.encode()

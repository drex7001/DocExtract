"""Envelope encryption for secrets at rest (ARCHITECTURE.md §17): TOTP secrets, webhook secrets, BYO LLM keys and
BYO storage credentials.

Every value gets its own random 256-bit data key (DEK). The value is encrypted with AES-256-GCM under the DEK, bound
to a caller-supplied context (e.g. `users.totp_secret:<user id>`) so ciphertexts can't be swapped between rows. The DEK
is wrapped by one of two key-encryption keys (KEKs):

- **version 1** — AES-256-GCM under a KEK derived from `ENCRYPTION_MASTER_KEY` (self-host default);
- **version 2** — by AWS KMS (`KMS_KEY_ARN`, D-043): KMS generates the DEK and returns it wrapped, with the value's
  context as the KMS encryption context. Unwrapped DEKs are cached for a few minutes per process.

Rotation re-wraps only the DEK (`docextract rotate-keys`): onto a new master key, from the master key onto KMS, or onto
another KMS key. The encrypted value itself is never touched, so the data AAD doesn't depend on the wrapping version.

Blob layout (bytes):
    v1: 0x01 | kid(8) | wrap_nonce(12) | wrapped_dek(48) | nonce(12) | ciphertext+tag
    v2: 0x02 | kid(8) | wrapped_len(2, big-endian) | KMS ciphertext blob | nonce(12) | ciphertext+tag
`kid` identifies the KEK (a master key, or a KMS key ARN), so values under previous keys are found and re-wrapped.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from docextract.config import Settings
from docextract.security.kms import KmsClient, KmsInvalidCiphertext
from docextract.security.tokens import derive_key

VERSION = 1  # local master key
KMS_VERSION = 2
DATA_AAD_VERSION = 1  # the value's AAD, the same whatever wraps its DEK
KID_LEN = 8
NONCE_LEN = 12
WRAPPED_DEK_LEN = 32 + 16
HEADER_LEN = 1 + KID_LEN + NONCE_LEN + WRAPPED_DEK_LEN + NONCE_LEN  # v1, nonce included
_TAG_LEN = 16
DEK_CACHE_TTL_S = 300.0
DEK_CACHE_SIZE = 1024


class DecryptionError(ValueError):
    """Unknown key, wrong context, corrupted or tampered ciphertext."""


@dataclass(frozen=True)
class EncryptedColumn:
    """A column holding envelope-encrypted blobs; `docextract rotate-keys` re-wraps every entry. A value's context is
    `<context_prefix>:<row id>`."""

    table: str
    column: str
    context_prefix: str = ""

    @property
    def prefix(self) -> str:
        return self.context_prefix or f"{self.table}.{self.column}"

    def context(self, row_id: object) -> str:
        return f"{self.prefix}:{row_id}"


ENCRYPTED_COLUMNS: tuple[EncryptedColumn, ...] = (
    EncryptedColumn("users", "totp_secret_enc", "users.totp_secret"),
    EncryptedColumn("webhook_endpoints", "secret_enc"),
    EncryptedColumn("webhook_endpoints", "previous_secret_enc"),
    EncryptedColumn("storage_configs", "options_enc"),
    EncryptedColumn("llm_credentials", "api_key_enc"),
)


def _kek_from_secret(secret: str) -> bytes:
    return derive_key(secret.strip(), "envelope/kek")


def _kid(kek: bytes) -> bytes:
    return hashlib.sha256(b"docextract/envelope/kid" + kek).digest()[:KID_LEN]


def kms_kid(key_arn: str) -> bytes:
    return hashlib.sha256(b"docextract/envelope/kms-kid" + key_arn.encode()).digest()[:KID_LEN]


def kid_of(blob: bytes) -> bytes:
    _parse(blob)
    return blob[1 : 1 + KID_LEN]


def _kms_context(context: str) -> dict[str, str]:
    return {"docextract:context": context}


@dataclass(frozen=True)
class _Parsed:
    version: int
    kid: bytes
    wrapped: bytes  # v1: wrap_nonce + wrapped DEK; v2: the KMS ciphertext blob
    payload: bytes  # nonce + ciphertext + tag (untouched by rewrapping)


def _parse(blob: bytes) -> _Parsed:
    if len(blob) < 1 + KID_LEN:
        raise DecryptionError("not an envelope-encrypted value")
    version, kid = blob[0], blob[1 : 1 + KID_LEN]
    if version == VERSION:
        if len(blob) < HEADER_LEN + _TAG_LEN:
            raise DecryptionError("not an envelope-encrypted value")
        return _Parsed(version, kid, blob[1 + KID_LEN : HEADER_LEN - NONCE_LEN], blob[HEADER_LEN - NONCE_LEN :])
    if version == KMS_VERSION:
        start = 1 + KID_LEN + 2
        size = int.from_bytes(blob[1 + KID_LEN : start], "big")
        if size == 0 or len(blob) < start + size + NONCE_LEN + _TAG_LEN:
            raise DecryptionError("not an envelope-encrypted value")
        return _Parsed(version, kid, blob[start : start + size], blob[start + size :])
    raise DecryptionError("not an envelope-encrypted value")


class _DekCache:
    """Unwrapped KMS data keys, per (wrapped key, context), for `ttl_s` — a KMS call per value per process, not per
    read."""

    def __init__(self, ttl_s: float, size: int, clock: Callable[[], float]) -> None:
        self._ttl_s, self._size, self._clock = ttl_s, size, clock
        self._entries: OrderedDict[tuple[bytes, str], tuple[float, bytes]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[bytes, str]) -> bytes | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry[0] <= self._clock():
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def put(self, key: tuple[bytes, str], dek: bytes) -> None:
        with self._lock:
            self._entries[key] = (self._clock() + self._ttl_s, dek)
            self._entries.move_to_end(key)
            while len(self._entries) > self._size:
                self._entries.popitem(last=False)


class Keyring:
    def __init__(
        self,
        current_secret: str | None,
        previous_secrets: list[str] | None = None,
        *,
        kms: KmsClient | None = None,
        kms_key_arn: str | None = None,
        kms_previous_key_arns: list[str] | None = None,
        dek_cache_ttl_s: float = DEK_CACHE_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._keks: dict[bytes, bytes] = {}
        local_current: bytes | None = None
        if current_secret is not None:
            current = _kek_from_secret(current_secret)
            local_current = _kid(current)
            self._keks[local_current] = current
        for secret in previous_secrets or []:
            kek = _kek_from_secret(secret)
            self._keks.setdefault(_kid(kek), kek)
        self._kms_arns: dict[bytes, str] = {}
        for arn in [*([kms_key_arn] if kms_key_arn else []), *(kms_previous_key_arns or [])]:
            self._kms_arns.setdefault(kms_kid(arn), arn)
        if self._kms_arns and kms is None:
            raise ValueError("a KMS client is required when KMS keys are configured")
        self._kms = kms
        if kms_key_arn is not None:
            self.current_kid = kms_kid(kms_key_arn)
        elif local_current is not None:
            self.current_kid = local_current
        else:
            raise ValueError("a master key or a KMS key is required")
        self._cache = _DekCache(dek_cache_ttl_s, DEK_CACHE_SIZE, clock)

    @classmethod
    def from_settings(cls, settings: Settings, *, kms: KmsClient | None = None) -> Keyring:
        previous = settings.encryption_previous_keys
        kms_previous = [arn.strip() for arn in (settings.kms_previous_key_arns or "").split(",") if arn.strip()]
        if (settings.kms_key_arn or kms_previous) and kms is None:
            from docextract.security.kms import BotocoreKms

            kms = BotocoreKms()
        master = settings.encryption_master_key
        return cls(
            master.get_secret_value() if master else None,
            [key for key in previous.get_secret_value().split(",") if key.strip()] if previous else [],
            kms=kms,
            kms_key_arn=settings.kms_key_arn,
            kms_previous_key_arns=kms_previous,
        )

    @property
    def uses_kms(self) -> bool:
        return self.current_kid in self._kms_arns

    def describe(self, kid: bytes) -> str:
        """Which key `kid` is, for messages (a KMS key ARN, or a master key's id)."""
        return self._kms_arns.get(kid, f"master key {kid.hex()}")

    def probe_kms(self) -> None:
        """Round trip through the current KMS key — GenerateDataKey, then Decrypt — bypassing the cache (doctor).
        Raises KmsError or DecryptionError."""
        if not self.uses_kms or self._kms is None:
            return
        arn, context = self._kms_arns[self.current_kid], _kms_context("doctor:probe")
        dek, wrapped = self._kms.generate_data_key(arn, context)
        try:
            unwrapped = self._kms.decrypt(arn, wrapped, context)
        except KmsInvalidCiphertext as exc:
            raise DecryptionError("KMS refused its own data key") from exc
        if unwrapped != dek:
            raise DecryptionError("KMS returned a different data key")

    def knows(self, kid: bytes) -> bool:
        return kid in self._keks or kid in self._kms_arns

    def encrypt(self, plaintext: bytes, *, context: str) -> bytes:
        if self.uses_kms:
            assert self._kms is not None
            arn = self._kms_arns[self.current_kid]
            dek, wrapped = self._kms.generate_data_key(arn, _kms_context(context))
            self._cache.put((wrapped, context), dek)
            header = self._kms_header(self.current_kid, wrapped)
        else:
            dek = AESGCM.generate_key(bit_length=256)
            header = self._wrap_local(self.current_kid, dek)
        nonce = os.urandom(NONCE_LEN)
        return header + nonce + AESGCM(dek).encrypt(nonce, plaintext, self._data_aad(context))

    def decrypt(self, blob: bytes, *, context: str) -> bytes:
        parsed = _parse(blob)
        dek = self._unwrap(parsed, context)
        nonce, ciphertext = parsed.payload[:NONCE_LEN], parsed.payload[NONCE_LEN:]
        try:
            return AESGCM(dek).decrypt(nonce, ciphertext, self._data_aad(context))
        except InvalidTag as exc:
            raise DecryptionError("ciphertext does not match its context or was tampered with") from exc

    def rewrap(self, blob: bytes, *, context: str) -> bytes | None:
        """Re-wrap the data key under the current KEK; None if it already is. The encrypted value itself is untouched.
        `context` is the value's (KMS binds wrapped keys to it)."""
        parsed = _parse(blob)
        if parsed.kid == self.current_kid:
            return None
        if self.uses_kms:
            assert self._kms is not None
            arn = self._kms_arns[self.current_kid]
            if parsed.version == KMS_VERSION and parsed.kid in self._kms_arns:
                wrapped = self._kms.re_encrypt(parsed.wrapped, self._kms_arns[parsed.kid], _kms_context(context), arn)
            else:
                wrapped = self._kms.encrypt(arn, self._unwrap(parsed, context), _kms_context(context))
            return self._kms_header(self.current_kid, wrapped) + parsed.payload
        return self._wrap_local(self.current_kid, self._unwrap(parsed, context)) + parsed.payload

    def _wrap_local(self, kid: bytes, dek: bytes) -> bytes:
        header = bytes([VERSION]) + kid
        wrap_nonce = os.urandom(NONCE_LEN)
        return header + wrap_nonce + AESGCM(self._keks[kid]).encrypt(wrap_nonce, dek, header)

    @staticmethod
    def _kms_header(kid: bytes, wrapped: bytes) -> bytes:
        return bytes([KMS_VERSION]) + kid + len(wrapped).to_bytes(2, "big") + wrapped

    def _unwrap(self, parsed: _Parsed, context: str) -> bytes:
        if parsed.version == KMS_VERSION:
            return self._unwrap_kms(parsed, context)
        kek = self._keks.get(parsed.kid)
        if kek is None:
            raise DecryptionError(
                f"value was encrypted with an unknown master key (kid {parsed.kid.hex()}); "
                "add the old key to DOCEXTRACT_ENCRYPTION_PREVIOUS_KEYS"
            )
        header = bytes([VERSION]) + parsed.kid
        try:
            return AESGCM(kek).decrypt(parsed.wrapped[:NONCE_LEN], parsed.wrapped[NONCE_LEN:], header)
        except InvalidTag as exc:
            raise DecryptionError("wrapped data key was tampered with") from exc

    def _unwrap_kms(self, parsed: _Parsed, context: str) -> bytes:
        arn = self._kms_arns.get(parsed.kid)
        if arn is None or self._kms is None:
            raise DecryptionError(
                f"value was wrapped by a KMS key this instance doesn't know (kid {parsed.kid.hex()}); "
                "add its ARN to DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS"
            )
        cached = self._cache.get((parsed.wrapped, context))
        if cached is not None:
            return cached
        try:
            dek = self._kms.decrypt(arn, parsed.wrapped, _kms_context(context))
        except KmsInvalidCiphertext as exc:
            raise DecryptionError("KMS refused the wrapped data key (wrong context or tampered)") from exc
        self._cache.put((parsed.wrapped, context), dek)
        return dek

    @staticmethod
    def _data_aad(context: str) -> bytes:
        return bytes([DATA_AAD_VERSION]) + b"|" + context.encode()

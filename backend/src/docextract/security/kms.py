"""AWS KMS for envelope encryption (ARCHITECTURE.md §17, D-043): KMS generates and wraps each secret's data key, so the
key that protects stored secrets never leaves KMS and every unwrap is an authorized, logged call (CloudTrail).

`KmsClient` is the small surface the keyring needs; `BotocoreKms` implements it with botocore and the platform's
standard credential chain (ECS task role, IRSA, instance profile, `AWS_*` variables — like obstore's, D-027). The calls
are synchronous: the keyring caches unwrapped data keys, so they happen when a secret is written and when a value is
first read in a process.
"""

from __future__ import annotations

import re
from typing import Any, Protocol

KEY_ARN = re.compile(r"^arn:aws[a-z-]*:kms:(?P<region>[a-z0-9-]+):\d{12}:key/[A-Za-z0-9-]+$")


class KmsError(RuntimeError):
    """KMS refused or couldn't be reached (permissions, a disabled key, the network). Not a property of the value."""


class KmsInvalidCiphertext(KmsError):
    """KMS rejected the wrapped key: tampered, wrapped under another key, or a different encryption context."""


def key_region(key_arn: str) -> str:
    match = KEY_ARN.match(key_arn)
    if match is None:
        raise ValueError(
            "must be a KMS key ARN (arn:aws:kms:<region>:<account>:key/<key id>); aliases aren't accepted because "
            "stored values remember the key they were wrapped with"
        )
    return match.group("region")


class KmsClient(Protocol):
    def generate_data_key(self, key_arn: str, context: dict[str, str]) -> tuple[bytes, bytes]:
        """A fresh 256-bit key: (plaintext, KMS ciphertext blob)."""
        ...

    def encrypt(self, key_arn: str, plaintext: bytes, context: dict[str, str]) -> bytes: ...

    def decrypt(self, key_arn: str, blob: bytes, context: dict[str, str]) -> bytes: ...

    def re_encrypt(self, blob: bytes, source_arn: str, source_context: dict[str, str], destination_arn: str) -> bytes:
        """Move a wrapped key to another KMS key inside KMS (the plaintext never comes out); same context."""
        ...


class BotocoreKms:
    def __init__(self, *, connect_timeout_s: float = 2.0, read_timeout_s: float = 5.0) -> None:
        import botocore.session
        from botocore.config import Config

        self._session = botocore.session.get_session()
        self._config = Config(
            connect_timeout=connect_timeout_s,
            read_timeout=read_timeout_s,
            retries={"max_attempts": 3, "mode": "standard"},
        )
        self._clients: dict[str, Any] = {}

    def _client(self, key_arn: str) -> Any:
        region = key_region(key_arn)
        client = self._clients.get(region)
        if client is None:
            client = self._clients[region] = self._session.create_client("kms", region_name=region, config=self._config)
        return client

    def _call(self, key_arn: str, operation: str, **params: Any) -> dict[str, Any]:
        from botocore.exceptions import BotoCoreError, ClientError

        try:
            response: dict[str, Any] = getattr(self._client(key_arn), operation)(**params)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("InvalidCiphertextException", "IncorrectKeyException"):
                raise KmsInvalidCiphertext(f"KMS refused the wrapped key ({code})") from None
            raise KmsError(f"KMS {operation} failed: {code or exc}") from None
        except BotoCoreError as exc:
            raise KmsError(f"KMS {operation} failed: {exc}") from None
        return response

    def generate_data_key(self, key_arn: str, context: dict[str, str]) -> tuple[bytes, bytes]:
        response = self._call(key_arn, "generate_data_key", KeyId=key_arn, KeySpec="AES_256", EncryptionContext=context)
        return bytes(response["Plaintext"]), bytes(response["CiphertextBlob"])

    def encrypt(self, key_arn: str, plaintext: bytes, context: dict[str, str]) -> bytes:
        response = self._call(key_arn, "encrypt", KeyId=key_arn, Plaintext=plaintext, EncryptionContext=context)
        return bytes(response["CiphertextBlob"])

    def decrypt(self, key_arn: str, blob: bytes, context: dict[str, str]) -> bytes:
        response = self._call(key_arn, "decrypt", KeyId=key_arn, CiphertextBlob=blob, EncryptionContext=context)
        return bytes(response["Plaintext"])

    def re_encrypt(self, blob: bytes, source_arn: str, source_context: dict[str, str], destination_arn: str) -> bytes:
        response = self._call(
            destination_arn,
            "re_encrypt",
            CiphertextBlob=blob,
            SourceKeyId=source_arn,
            SourceEncryptionContext=source_context,
            DestinationKeyId=destination_arn,
            DestinationEncryptionContext=source_context,
        )
        return bytes(response["CiphertextBlob"])

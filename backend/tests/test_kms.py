"""AWS KMS envelope keys (§17, D-043): data keys generated and wrapped by KMS with the value's context, cached briefly,
values under the master key still readable and moved onto KMS by `rotate-keys`, rotation between KMS keys inside KMS,
the doctor's round trip, and the botocore requests themselves (Stubber)."""

from __future__ import annotations

import json
import os
import uuid
from collections import Counter
from collections.abc import Iterator

import pytest
from botocore.stub import Stubber
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, update

from docextract import doctor
from docextract.auth import totp
from docextract.auth.models import User
from docextract.db.engine import Database
from docextract.plugins import PluginRegistry
from docextract.security import kms as kms_module
from docextract.security.envelope import KMS_VERSION, DecryptionError, Keyring, kid_of, kms_kid
from docextract.security.kms import BotocoreKms, KmsError, KmsInvalidCiphertext, key_region
from docextract.security.rotation import key_status, rewrap_all

from .authutil import create_user
from .conftest import make_settings

ARN = "arn:aws:kms:eu-west-1:123456789012:key/11111111-2222-3333-4444-555555555555"
NEW_ARN = "arn:aws:kms:eu-west-1:123456789012:key/mrk-0123456789abcdef0123456789abcdef"
MASTER = "kms-test-master-key-" + "m" * 40


class FakeKms:
    """KMS with real AES-GCM wrapping: one key per ARN, the encryption context authenticated, every call counted."""

    def __init__(self, *arns: str) -> None:
        self._keys = {arn: AESGCM.generate_key(bit_length=256) for arn in arns}
        self.calls: Counter[str] = Counter()
        self.down = False

    def _check(self, operation: str, arn: str) -> bytes:
        self.calls[operation] += 1
        if self.down:
            raise KmsError(f"KMS {operation} failed: EndpointConnectionError")
        if arn not in self._keys:
            raise KmsError(f"KMS {operation} failed: NotFoundException")
        return self._keys[arn]

    @staticmethod
    def _aad(arn: str, context: dict[str, str]) -> bytes:
        return json.dumps([arn, sorted(context.items())]).encode()

    def _wrap(self, arn: str, plaintext: bytes, context: dict[str, str]) -> bytes:
        nonce = os.urandom(12)
        body = AESGCM(self._keys[arn]).encrypt(nonce, plaintext, self._aad(arn, context))
        return arn.encode().ljust(120, b"\0") + nonce + body

    def _unwrap(self, arn: str, blob: bytes, context: dict[str, str]) -> bytes:
        if blob[:120].rstrip(b"\0").decode() != arn:
            raise KmsInvalidCiphertext("KMS refused the wrapped key (IncorrectKeyException)")
        try:
            return AESGCM(self._keys[arn]).decrypt(blob[120:132], blob[132:], self._aad(arn, context))
        except InvalidTag:
            raise KmsInvalidCiphertext("KMS refused the wrapped key (InvalidCiphertextException)") from None

    def generate_data_key(self, key_arn: str, context: dict[str, str]) -> tuple[bytes, bytes]:
        self._check("generate_data_key", key_arn)
        dek = AESGCM.generate_key(bit_length=256)
        return dek, self._wrap(key_arn, dek, context)

    def encrypt(self, key_arn: str, plaintext: bytes, context: dict[str, str]) -> bytes:
        self._check("encrypt", key_arn)
        return self._wrap(key_arn, plaintext, context)

    def decrypt(self, key_arn: str, blob: bytes, context: dict[str, str]) -> bytes:
        self._check("decrypt", key_arn)
        return self._unwrap(key_arn, blob, context)

    def re_encrypt(self, blob: bytes, source_arn: str, source_context: dict[str, str], destination_arn: str) -> bytes:
        self._check("re_encrypt", destination_arn)
        return self._wrap(destination_arn, self._unwrap(source_arn, blob, source_context), source_context)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_kms_wraps_each_data_key_with_the_value_context_and_caches_it() -> None:
    fake, clock = FakeKms(ARN), Clock()
    keyring = Keyring(None, kms=fake, kms_key_arn=ARN, dek_cache_ttl_s=300, clock=clock)
    blob = keyring.encrypt(b"whsec_abc", context="webhook_endpoints.secret_enc:1")
    assert blob[0] == KMS_VERSION
    assert kid_of(blob) == kms_kid(ARN) == keyring.current_kid
    assert b"whsec_abc" not in blob

    assert keyring.decrypt(blob, context="webhook_endpoints.secret_enc:1") == b"whsec_abc"
    assert fake.calls == Counter(generate_data_key=1)  # the key that wrapped it is cached

    clock.now += 301
    other_process = Keyring(None, kms=fake, kms_key_arn=ARN, clock=clock)
    for _ in range(3):
        assert other_process.decrypt(blob, context="webhook_endpoints.secret_enc:1") == b"whsec_abc"
    assert fake.calls["decrypt"] == 1


def test_a_value_moved_to_another_row_or_tampered_with_is_refused() -> None:
    fake = FakeKms(ARN)
    blob = Keyring(None, kms=fake, kms_key_arn=ARN).encrypt(b"secret", context="users.totp_secret:alice")
    fresh = Keyring(None, kms=fake, kms_key_arn=ARN)
    with pytest.raises(DecryptionError, match="KMS refused"):
        fresh.decrypt(blob, context="users.totp_secret:mallory")
    for position in (0, 3, 15, len(blob) - 20, len(blob) - 1):
        tampered = bytearray(blob)
        tampered[position] ^= 0x01
        with pytest.raises(DecryptionError):
            fresh.decrypt(bytes(tampered), context="users.totp_secret:alice")


def test_kms_outages_are_infrastructure_errors_not_bad_values() -> None:
    fake = FakeKms(ARN)
    blob = Keyring(None, kms=fake, kms_key_arn=ARN).encrypt(b"secret", context="c")
    fake.down = True
    with pytest.raises(KmsError):
        Keyring(None, kms=fake, kms_key_arn=ARN).decrypt(blob, context="c")
    with pytest.raises(KmsError):
        Keyring(None, kms=fake, kms_key_arn=ARN).encrypt(b"x", context="c")


def test_master_key_values_stay_readable_and_move_onto_kms() -> None:
    fake = FakeKms(ARN)
    old = Keyring(MASTER).encrypt(b"secret", context="c")
    keyring = Keyring(MASTER, kms=fake, kms_key_arn=ARN)
    assert keyring.uses_kms
    assert keyring.decrypt(old, context="c") == b"secret"
    assert keyring.knows(kid_of(old))

    moved = keyring.rewrap(old, context="c")
    assert moved is not None
    assert moved[0] == KMS_VERSION
    assert moved.endswith(old[-(len(b"secret") + 16 + 12) :])  # the value's nonce + ciphertext untouched
    assert Keyring(None, kms=fake, kms_key_arn=ARN).decrypt(moved, context="c") == b"secret"
    assert keyring.rewrap(moved, context="c") is None
    assert fake.calls["encrypt"] == 1


def test_another_kms_key_rewraps_inside_kms_and_back_to_a_master_key() -> None:
    fake = FakeKms(ARN, NEW_ARN)
    blob = Keyring(None, kms=fake, kms_key_arn=ARN).encrypt(b"secret", context="c")
    with pytest.raises(DecryptionError, match="DOCEXTRACT_KMS_PREVIOUS_KEY_ARNS"):
        Keyring(None, kms=fake, kms_key_arn=NEW_ARN).decrypt(blob, context="c")

    rotated = Keyring(None, kms=fake, kms_key_arn=NEW_ARN, kms_previous_key_arns=[ARN])
    moved = rotated.rewrap(blob, context="c")
    assert moved is not None
    assert kid_of(moved) == kms_kid(NEW_ARN)
    assert fake.calls["re_encrypt"] == 1
    assert Keyring(None, kms=fake, kms_key_arn=NEW_ARN).decrypt(moved, context="c") == b"secret"

    leaving = Keyring(MASTER, kms=fake, kms_previous_key_arns=[NEW_ARN])
    assert not leaving.uses_kms
    local = leaving.rewrap(moved, context="c")
    assert local is not None
    assert local[0] == 1
    assert Keyring(MASTER).decrypt(local, context="c") == b"secret"


def test_settings_accept_key_arns_and_need_a_master_key_or_kms() -> None:
    settings = make_settings(encryption_master_key=None, kms_key_arn=ARN, kms_previous_key_arns=f" {NEW_ARN} ,")
    assert settings.kms_key_arn == ARN
    assert key_region(NEW_ARN) == "eu-west-1"
    with pytest.raises(ValidationError, match="aliases aren't accepted"):
        make_settings(kms_key_arn="arn:aws:kms:eu-west-1:123456789012:alias/docextract")
    with pytest.raises(ValidationError, match="KMS key ARN"):
        make_settings(kms_previous_key_arns="not-an-arn")
    with pytest.raises(ValidationError, match="ENCRYPTION_MASTER_KEY is required"):
        make_settings(encryption_master_key=None)


def test_from_settings_builds_a_botocore_client_only_for_kms(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeKms(ARN)
    monkeypatch.setattr(kms_module, "BotocoreKms", lambda: fake)
    keyring = Keyring.from_settings(make_settings(encryption_master_key=None, kms_key_arn=ARN))
    assert keyring.uses_kms
    assert keyring.decrypt(keyring.encrypt(b"x", context="c"), context="c") == b"x"
    assert not Keyring.from_settings(make_settings()).uses_kms


@pytest.fixture
def kms_everywhere(monkeypatch: pytest.MonkeyPatch) -> FakeKms:
    fake = FakeKms(ARN, NEW_ARN)
    monkeypatch.setattr(kms_module, "BotocoreKms", lambda: fake)
    return fake


async def test_rotate_keys_moves_stored_values_onto_kms(admin_db: Database, kms_everywhere: FakeKms) -> None:
    master_ring = Keyring.from_settings(make_settings(encryption_master_key=SecretStr(MASTER)))
    users = [await create_user(admin_db) for _ in range(2)]
    async with admin_db.sessionmaker() as session, session.begin():
        for user in users:
            blob = master_ring.encrypt(f"totp-{user.id}".encode(), context=totp.totp_context(user.id))
            await session.execute(update(User).where(User.id == user.id).values(totp_secret_enc=blob))
    moving = Keyring.from_settings(
        make_settings(encryption_master_key=SecretStr(MASTER), kms_key_arn=ARN), kms=kms_everywhere
    )
    try:
        before = await key_status(admin_db.engine, moving)
        assert before.previous >= 2
        after = await rewrap_all(admin_db.engine, moving)
        assert after.previous == 0
        kms_only = Keyring(None, kms=kms_everywhere, kms_key_arn=ARN)
        async with admin_db.sessionmaker() as session:
            for user in users:
                blob = (await session.execute(select(User.totp_secret_enc).where(User.id == user.id))).scalar_one()
                assert blob is not None
                assert kid_of(bytes(blob)) == kms_kid(ARN)
                plain = kms_only.decrypt(bytes(blob), context=totp.totp_context(user.id))
                assert plain == f"totp-{user.id}".encode()
    finally:
        async with admin_db.sessionmaker() as session, session.begin():
            await session.execute(
                update(User).where(User.id.in_([user.id for user in users])).values(totp_secret_enc=None)
            )


async def test_doctor_round_trips_through_kms(migrated_database: str, kms_everywhere: FakeKms) -> None:
    settings = make_settings(kms_key_arn=ARN)  # the test master key stays readable
    ctx = doctor.DoctorContext(settings, PluginRegistry(settings=settings))
    results = {r.name: r for r in await doctor.run_doctor(settings, ctx.registry)}
    assert results["encryption"].status in (doctor.Status.OK, doctor.Status.WARN)
    assert "KMS key" in results["encryption"].message
    assert kms_everywhere.calls["generate_data_key"] >= 1
    assert kms_everywhere.calls["decrypt"] >= 1

    kms_everywhere.down = True
    results = {r.name: r for r in await doctor.run_doctor(settings, ctx.registry)}
    assert results["encryption"].status is doctor.Status.FAIL
    assert "kms:GenerateDataKey" in (results["encryption"].hint or "")


# --- botocore: the requests KMS receives --------------------------------------------------------------------------


@pytest.fixture
def stubbed(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[BotocoreKms, Stubber]]:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIDEXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    client = BotocoreKms()
    stubber = Stubber(client._client(ARN))
    with stubber:
        yield client, stubber
    stubber.assert_no_pending_responses()


def test_botocore_requests(stubbed: tuple[BotocoreKms, Stubber]) -> None:
    client, stubber = stubbed
    context = {"docextract:context": "c"}
    stubber.add_response(
        "generate_data_key",
        {"Plaintext": b"k" * 32, "CiphertextBlob": b"wrapped", "KeyId": ARN},
        {"KeyId": ARN, "KeySpec": "AES_256", "EncryptionContext": context},
    )
    stubber.add_response(
        "decrypt",
        {"Plaintext": b"k" * 32, "KeyId": ARN},
        {"KeyId": ARN, "CiphertextBlob": b"wrapped", "EncryptionContext": context},
    )
    stubber.add_response(
        "encrypt",
        {"CiphertextBlob": b"wrapped-2", "KeyId": ARN},
        {"KeyId": ARN, "Plaintext": b"k" * 32, "EncryptionContext": context},
    )
    stubber.add_response(
        "re_encrypt",
        {"CiphertextBlob": b"wrapped-3", "KeyId": ARN},
        {
            "CiphertextBlob": b"wrapped",
            "SourceKeyId": NEW_ARN,
            "SourceEncryptionContext": context,
            "DestinationKeyId": ARN,
            "DestinationEncryptionContext": context,
        },
    )
    assert client.generate_data_key(ARN, context) == (b"k" * 32, b"wrapped")
    assert client.decrypt(ARN, b"wrapped", context) == b"k" * 32
    assert client.encrypt(ARN, b"k" * 32, context) == b"wrapped-2"
    assert client.re_encrypt(b"wrapped", NEW_ARN, context, ARN) == b"wrapped-3"


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("InvalidCiphertextException", KmsInvalidCiphertext),
        ("IncorrectKeyException", KmsInvalidCiphertext),
        ("AccessDeniedException", KmsError),
        ("DisabledException", KmsError),
    ],
)
def test_botocore_errors_are_classified(stubbed: tuple[BotocoreKms, Stubber], code: str, error: type) -> None:
    client, stubber = stubbed
    stubber.add_client_error("decrypt", service_error_code=code, http_status_code=400)
    with pytest.raises(error, match=code):
        client.decrypt(ARN, b"wrapped", {"docextract:context": "c"})


def test_clients_are_per_region() -> None:
    client = BotocoreKms()
    other = "arn:aws:kms:us-east-2:123456789012:key/" + str(uuid.uuid4())
    assert client._client(ARN).meta.region_name == "eu-west-1"
    assert client._client(other).meta.region_name == "us-east-2"
    assert client._client(ARN) is client._client(ARN)

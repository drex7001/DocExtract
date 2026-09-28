from __future__ import annotations

import time
import uuid

import pytest

from docextract.ids import (
    InvalidPublicIdError,
    decode_public_id,
    encode_public_id,
    new_request_id,
    uuid7,
    uuid7_timestamp_ms,
)


def test_uuid7_version_variant_and_timestamp() -> None:
    before = time.time_ns() // 1_000_000
    value = uuid7()
    after = time.time_ns() // 1_000_000
    assert value.version == 7
    assert value.variant == uuid.RFC_4122
    assert before <= uuid7_timestamp_ms(value) <= after + 1


def test_uuid7_is_strictly_increasing() -> None:
    values = [uuid7() for _ in range(20_000)]  # many share a millisecond
    assert values == sorted(values)
    assert len(set(values)) == len(values)


def test_public_id_round_trip() -> None:
    value = uuid7()
    public_id = encode_public_id("ext", value)
    assert public_id.startswith("ext_")
    assert len(public_id) == 4 + 26
    assert decode_public_id("ext", public_id) == value
    assert decode_public_id("ext", public_id.lower()) == value  # Crockford decoding is case-insensitive


def test_public_ids_sort_like_their_uuids() -> None:
    values = [uuid7() for _ in range(100)]
    assert sorted(encode_public_id("ext", v) for v in values) == [encode_public_id("ext", v) for v in sorted(values)]


def test_extremes() -> None:
    assert decode_public_id("tpl", encode_public_id("tpl", uuid.UUID(int=0))) == uuid.UUID(int=0)
    top = uuid.UUID(int=(1 << 128) - 1)
    assert encode_public_id("tpl", top) == "tpl_7ZZZZZZZZZZZZZZZZZZZZZZZZZ"
    assert decode_public_id("tpl", "tpl_7ZZZZZZZZZZZZZZZZZZZZZZZZZ") == top


@pytest.mark.parametrize(
    "bad",
    [
        "tpl_01ARZ3NDEKTSV4RRFFQ69G5FAV",  # wrong prefix
        "ext_01ARZ3NDEKTSV4RRFFQ69G5FA",  # too short
        "ext_01ARZ3NDEKTSV4RRFFQ69G5FAVX",  # too long
        "ext_01ARZ3NDEKTSV4RRFFQ69G5FU!",  # invalid character
        "ext_8ZZZZZZZZZZZZZZZZZZZZZZZZZ",  # overflows 128 bits
    ],
)
def test_invalid_public_ids_are_rejected(bad: str) -> None:
    with pytest.raises(InvalidPublicIdError):
        decode_public_id("ext", bad)


def test_prefix_validation_and_request_ids() -> None:
    with pytest.raises(ValueError, match="prefix"):
        encode_public_id("EXT", uuid7())
    assert new_request_id().startswith("req_")

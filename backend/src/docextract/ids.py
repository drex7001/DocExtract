"""Identifiers: UUIDv7 primary keys and prefixed Crockford-base32 public IDs (ARCHITECTURE.md §7).

Python 3.12 has no `uuid.uuid7` and PostgreSQL 16 has no `uuidv7()`, so UUIDv7 is generated here
(RFC 9562; 12-bit counter in `rand_a` keeps IDs strictly increasing within a process).
"""

from __future__ import annotations

import os
import re
import threading
import time
import uuid

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_DECODE = {char: index for index, char in enumerate(_ALPHABET)}
_DECODE.update({char.lower(): index for char, index in list(_DECODE.items())})
_DECODE.update({"O": 0, "o": 0, "I": 1, "i": 1, "L": 1, "l": 1})
_ENCODED_LEN = 26  # ceil(128 / 5); the first character carries only 3 bits
_PREFIX_RE = re.compile(r"^[a-z]{2,5}$")

_lock = threading.Lock()
_last_ms = 0
_counter = 0


def uuid7() -> uuid.UUID:
    global _last_ms, _counter
    with _lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            # Random start in the lower half leaves headroom for same-millisecond increments.
            _counter = int.from_bytes(os.urandom(2), "big") & 0x7FF
        else:
            # Same millisecond, or the clock went backwards: keep the last timestamp and count up.
            _counter += 1
            if _counter > 0xFFF:
                _last_ms += 1
                _counter = 0
        timestamp_ms, counter = _last_ms, _counter
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = (
        (timestamp_ms & ((1 << 48) - 1)) << 80
        | 0x7 << 76  # version 7
        | counter << 64
        | 0b10 << 62  # RFC 9562 variant
        | rand_b
    )
    return uuid.UUID(int=value)


def uuid7_timestamp_ms(value: uuid.UUID) -> int:
    return value.int >> 80


class InvalidPublicIdError(ValueError):
    pass


def encode_public_id(prefix: str, value: uuid.UUID) -> str:
    if not _PREFIX_RE.match(prefix):
        raise ValueError(f"invalid public id prefix {prefix!r}")
    number = value.int
    chars = []
    for _ in range(_ENCODED_LEN):
        chars.append(_ALPHABET[number & 31])
        number >>= 5
    return f"{prefix}_{''.join(reversed(chars))}"


def decode_public_id(prefix: str, public_id: str) -> uuid.UUID:
    expected = f"{prefix}_"
    if not public_id.startswith(expected):
        raise InvalidPublicIdError(f"expected an id starting with {expected!r}")
    body = public_id[len(expected) :]
    if len(body) != _ENCODED_LEN:
        raise InvalidPublicIdError("malformed id")
    number = 0
    for char in body:
        digit = _DECODE.get(char)
        if digit is None:
            raise InvalidPublicIdError("malformed id")
        number = number << 5 | digit
    if number >= 1 << 128:
        raise InvalidPublicIdError("malformed id")
    return uuid.UUID(int=number)


def new_request_id() -> str:
    return encode_public_id("req", uuid7())

"""argon2id password hashing (ARCHITECTURE.md §6.1) and the password policy."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from docextract.errors import APIError

MIN_LENGTH = 10
MAX_LENGTH = 256

# argon2-cffi defaults follow RFC 9106's low-memory profile (argon2id, t=3, m=64 MiB, p=4).
_hasher = PasswordHasher()
# Verified when the account doesn't exist, so response time doesn't reveal whether it does.
_DUMMY_HASH = _hasher.hash("docextract-timing-equalizer")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str | None, password: str) -> tuple[bool, bool]:
    """(matches, needs_rehash). A missing hash still costs one verification."""
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False, False
    if password_hash is None:
        return False, False
    return True, _hasher.check_needs_rehash(password_hash)


def check_password_policy(password: str, *, field: str = "password") -> None:
    if len(password) < MIN_LENGTH:
        raise APIError(400, "weak_password", f"Use at least {MIN_LENGTH} characters.", field=field)
    if len(password) > MAX_LENGTH:
        raise APIError(400, "weak_password", f"Use at most {MAX_LENGTH} characters.", field=field)
    if not password.strip():
        raise APIError(400, "weak_password", "The password can't be blank.", field=field)

"""Argon2id password handling; never log inputs or encoded hashes.

Each operation uses 19 MiB, two iterations, one lane; at most four run
concurrently per process. Deployment must size total workers accordingly.
"""

import threading
import unicodedata

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

MAX_USERNAME_BYTES = 128
MAX_PASSWORD_BYTES = 1024
MIN_PASSWORD_CHARS = 12
_hasher = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1, hash_len=32, salt_len=16, type=Type.ID)
_slots = threading.BoundedSemaphore(4)
# This is not an account or usable credential. The randomized hash is created
# once per process and gives missing users the same Argon2 verification work.
_dummy_hash = _hasher.hash("not-a-real-account-dummy-value")


def normalize_username(username: str) -> str:
    try:
        if len(username.encode("utf-8")) > MAX_USERNAME_BYTES:
            raise ValueError("invalid username")
        normalized = unicodedata.normalize("NFKC", username).strip().casefold()
        size = len(normalized.encode("utf-8"))
    except UnicodeError:
        raise ValueError("invalid username") from None
    if not normalized or size > MAX_USERNAME_BYTES or any(ord(c) < 32 or ord(c) == 127 for c in normalized):
        raise ValueError("invalid username")
    return normalized


def validate_password(password: str) -> None:
    try:
        size = len(password.encode("utf-8"))
    except UnicodeError:
        raise ValueError("invalid password") from None
    if len(password) < MIN_PASSWORD_CHARS or size > MAX_PASSWORD_BYTES:
        raise ValueError("invalid password length")


def hash_password(password: str) -> str:
    validate_password(password)
    with _slots:
        return _hasher.hash(password)


def verify_password(password: str, encoded_hash: str | None) -> bool:
    """For unknown users pass None; malformed or oversized inputs fail closed."""
    try:
        valid_input = len(password.encode("utf-8")) <= MAX_PASSWORD_BYTES
    except UnicodeError:
        valid_input = False
    candidate = password if valid_input else "invalid-input-dummy"
    with _slots:
        try:
            matches = _hasher.verify(encoded_hash if encoded_hash is not None else _dummy_hash, candidate)
        except VerifyMismatchError:
            matches = False
        except (InvalidHashError, VerificationError):
            # A corrupt stored hash must not bypass the normal work factor.
            try:
                _hasher.verify(_dummy_hash, candidate)
            except VerifyMismatchError:
                pass
            matches = False
    return bool(matches and valid_input and encoded_hash is not None)

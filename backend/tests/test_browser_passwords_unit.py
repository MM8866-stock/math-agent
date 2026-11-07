"""Real Argon2 tests; run with --noconftest (no database or network)."""

import pytest
from argon2 import Type, extract_parameters

from app.auth import passwords


def test_real_argon2_parameters_salts_and_verification():
    secret = "test-only password 42"
    first = passwords.hash_password(secret)
    second = passwords.hash_password(secret)
    assert first != second
    params = extract_parameters(first)
    assert params.type == Type.ID
    assert (params.memory_cost, params.time_cost, params.parallelism) == (19456, 2, 1)
    assert (params.hash_len, params.salt_len) == (32, 16)
    assert passwords.verify_password(secret, first)
    assert passwords.verify_password(secret, second)
    assert not passwords.verify_password("wrong test password", first)


@pytest.mark.parametrize("value", ["short", "x" * 1025, "数" * 342, "\ud800" * 12])
def test_password_creation_rejects_out_of_bounds_without_echo(value):
    with pytest.raises(ValueError) as caught:
        passwords.hash_password(value)
    assert value not in str(caught.value)


def test_password_byte_boundary_and_missing_corrupt_hashes():
    secret = "x" * 1024
    encoded = passwords.hash_password(secret)
    assert passwords.verify_password(secret, encoded)
    assert not passwords.verify_password(secret + "x", encoded)
    assert not passwords.verify_password("\ud800", encoded)
    assert not passwords.verify_password("not-a-real-account-dummy-value", None)
    assert not passwords.verify_password(secret, "corrupt")
    assert not passwords.verify_password(secret, "")


def test_username_normalization_and_casefold():
    assert passwords.normalize_username("  Ａlice  ") == "alice"
    assert passwords.normalize_username("Straße") == "strasse"
    assert passwords.normalize_username("数学用户") == "数学用户"


@pytest.mark.parametrize("value", ["", "  ", "a\x00b", "a\x7fb", "a" * 129, "\ud800"])
def test_invalid_username_is_rejected_without_echo(value):
    with pytest.raises(ValueError) as caught:
        passwords.normalize_username(value)
    assert not value or value not in str(caught.value)

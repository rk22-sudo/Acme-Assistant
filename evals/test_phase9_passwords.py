import pytest

from app.passwords import DUMMY_HASH, hash_password, verify_password


def test_password_hash_roundtrip():
    encoded = hash_password("correct horse battery")
    assert encoded.startswith("scrypt$16384$8$1$")
    assert verify_password("correct horse battery", encoded)


def test_wrong_password_does_not_verify():
    assert not verify_password("wrong password", hash_password("correct horse battery"))


def test_same_password_gets_distinct_salted_hashes():
    assert hash_password("correct horse battery") != hash_password("correct horse battery")


@pytest.mark.parametrize("encoded", ["", "not-a-hash", "scrypt$999999999999$8$1$bad$bad", "scrypt$16384$8$1$%%%$%%%"])
def test_malformed_hash_returns_false(encoded):
    assert verify_password("correct horse battery", encoded) is False


@pytest.mark.parametrize("password", ["short", "x" * 129])
def test_password_length_limits(password):
    with pytest.raises(ValueError):
        hash_password(password)


def test_dummy_hash_is_usable_for_unknown_email_verification():
    assert not verify_password("some user password", DUMMY_HASH)

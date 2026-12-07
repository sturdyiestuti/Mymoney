"""Security unit tests for Argon2id password hashing, tokens, and OTP."""

import pytest
from backend.app.core.security import (
    ARGON2_HASH_LEN,
    ARGON2_MEMORY_COST,
    ARGON2_PARALLELISM,
    ARGON2_SALT_LEN,
    ARGON2_TIME_COST,
    compute_otp_hmac,
    generate_otp_code,
    generate_reset_token,
    generate_session_token,
    hash_password,
    hash_reset_token,
    hash_session_token,
    verify_otp_hmac,
    verify_password,
)


def test_argon2id_is_actual_algorithm_used():
    """Verify that hash_password produces a valid Argon2id hash with expected parameters."""
    password = "TestPassword_123!Safe"
    hashed = hash_password(password)

    # Must start with standard Argon2id identifier and version
    assert hashed.startswith("$argon2id$v=19$")

    # Must encode the explicit OWASP parameters
    expected_params = f"m={ARGON2_MEMORY_COST},t={ARGON2_TIME_COST},p={ARGON2_PARALLELISM}"
    assert expected_params in hashed

    # Must fit well within database VARCHAR(255) column limit
    assert len(hashed) <= 255


def test_correct_password_verifies_successfully():
    """Verify that the correct password verifies against its Argon2id hash."""
    password = "CorrectHorseBatteryStaple_42!"
    hashed = hash_password(password)

    assert verify_password(password, hashed) is True


def test_incorrect_password_fails_verification():
    """Verify that an incorrect password fails verification."""
    password = "CorrectPassword_42!"
    wrong_password = "IncorrectPassword_42!"
    hashed = hash_password(password)

    assert verify_password(wrong_password, hashed) is False


def test_different_passwords_produce_different_hashes():
    """Verify that different passwords produce distinct hashes."""
    h1 = hash_password("UserPassword_Alpha")
    h2 = hash_password("UserPassword_Beta")

    assert h1 != h2


def test_same_password_produces_unique_salted_hashes():
    """Verify that the same password hashed twice produces unique salted hashes (unique CSPRNG salt)."""
    password = "IdenticalPasswordForTwoUsers!"
    h1 = hash_password(password)
    h2 = hash_password(password)

    # Hashes must differ because each receives an independent 16-byte random salt
    assert h1 != h2

    # Both hashes must independently verify the original password
    assert verify_password(password, h1) is True
    assert verify_password(password, h2) is True


def test_malformed_and_invalid_hashes_fail_safely():
    """Verify that malformed, corrupted, or non-string inputs fail safely without exceptions."""
    password = "ValidPassword_999!"

    malformed_inputs = [
        "",
        "not_a_hash",
        "$argon2id$",
        "$argon2id$v=19$m=65536,t=3,p=4$",
        "$argon2id$v=19$m=65536,t=3,p=4$corrupted_salt$corrupted_digest",
        None,
        12345,
        {},
        [],
    ]

    for bad_hash in malformed_inputs:
        assert verify_password(password, bad_hash) is False

    # Also verify non-string password input fails safely
    assert verify_password(None, hash_password(password)) is False
    assert verify_password(12345, hash_password(password)) is False


def test_rejects_scrypt_and_weaker_algorithms_without_silent_fallback():
    """Verify that legacy scrypt, bcrypt, or weaker algorithm hashes are rejected without fallback."""
    password = "MyTestPassword_123"

    # Scrypt format hash
    scrypt_hash = "scrypt$16384$8$1$6162636465666768696a6b6c6d6e6f70$deadbeef"
    assert verify_password(password, scrypt_hash) is False

    # Bcrypt format hash
    bcrypt_hash = "$2b$12$e8kZ1q6W5xXj7P9r4T2b3.ABCDEF1234567890abcdefghijklm"
    assert verify_password(password, bcrypt_hash) is False

    # Plain MD5 / SHA-256 hex
    md5_hash = "5d41402abc4b2a76b9719d911017c592"
    assert verify_password(password, md5_hash) is False


def test_hash_password_type_safety():
    """Verify that hash_password raises TypeError if non-string is passed."""
    with pytest.raises(TypeError):
        hash_password(None)

    with pytest.raises(TypeError):
        hash_password(123456)


def test_session_and_reset_token_generation():
    """Verify session and reset tokens generate high-entropy random strings and SHA-256 digests."""
    t1 = generate_session_token()
    t2 = generate_session_token()
    assert t1 != t2
    assert len(t1) >= 40

    h1 = hash_session_token(t1)
    h2 = hash_session_token(t2)
    assert h1 != h2
    assert len(h1) == 64  # SHA-256 hex digest length

    r1 = generate_reset_token()
    r2 = generate_reset_token()
    assert r1 != r2
    assert len(hash_reset_token(r1)) == 64


def test_otp_code_and_hmac_verification(monkeypatch):
    """Verify OTP 6-digit generation and constant-time HMAC verification."""
    monkeypatch.setenv("OTP_HMAC_SECRET", "this-is-a-valid-secure-otp-secret-32-bytes-long!")

    code = generate_otp_code()
    assert len(code) == 6
    assert code.isdigit()

    user_id = "test-user-uuid-12345"
    stored_hmac = compute_otp_hmac(user_id, code)

    assert verify_otp_hmac(user_id, code, stored_hmac) is True
    assert verify_otp_hmac(user_id, "000000", stored_hmac) is False
    assert verify_otp_hmac("other-user-uuid", code, stored_hmac) is False

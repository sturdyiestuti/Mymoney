import hashlib

from root_auth import (
    PASSWORD_HASH_ITERATIONS,
    SESSION_TTL_SECONDS,
    LoginAttemptLimiter,
    create_session_cookie,
    load_auth_config,
    read_session_csrf,
    verify_csrf_token,
    verify_owner_password,
)


def _password_hash(password):
    salt = b"root-auth-salt!!"
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode(),
        salt,
        PASSWORD_HASH_ITERATIONS,
    )
    return f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def test_auth_configuration_requires_valid_hash_and_long_secret():
    password_hash = _password_hash("test-owner-password")
    assert load_auth_config({
        "MYMONEY_OWNER_PASSWORD_HASH": password_hash,
        "MYMONEY_SESSION_SECRET": "x" * 31,
    }) is None

    config = load_auth_config({
        "MYMONEY_OWNER_PASSWORD_HASH": password_hash,
        "MYMONEY_SESSION_SECRET": "x" * 32,
    })
    assert config is not None
    assert config.password_hash == password_hash
    assert load_auth_config({
        "MYMONEY_OWNER_PASSWORD_HASH": "invalid",
        "MYMONEY_SESSION_SECRET": "x" * 32,
    }) is None


def test_owner_password_hash_verifies_without_storing_plaintext():
    password_hash = _password_hash("test-owner-password")
    assert verify_owner_password("test-owner-password", password_hash)
    assert not verify_owner_password("incorrect", password_hash)
    assert not verify_owner_password("test-owner-password", "invalid")


def test_signed_session_and_csrf_tokens_reject_tampering_and_expiration():
    secret = b"test-session-secret-with-more-than-32-bytes"
    cookie, csrf_token = create_session_cookie(secret, now=1000)

    assert read_session_csrf(cookie, secret, now=1001) == csrf_token
    assert read_session_csrf(cookie, secret, now=1000 + SESSION_TTL_SECONDS) is None
    assert read_session_csrf(cookie + "x", secret, now=1001) is None
    assert read_session_csrf(cookie, b"different-secret" * 3, now=1001) is None
    assert verify_csrf_token(csrf_token, csrf_token)
    assert not verify_csrf_token(csrf_token, "attacker-token")
    assert not verify_csrf_token(csrf_token, None)


def test_login_attempt_limiter_enforces_window_and_client_cap():
    limiter = LoginAttemptLimiter(limit=2, window_seconds=10, max_clients=1)
    assert limiter.allow("127.0.0.1", now=100)
    assert limiter.allow("127.0.0.1", now=101)
    assert not limiter.allow("127.0.0.1", now=102)
    assert not limiter.allow("attacker", now=102)
    assert limiter.allow("127.0.0.1", now=111)

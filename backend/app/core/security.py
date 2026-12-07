"""Security utilities: password hashing, session token hashing, and OTP HMAC."""

import hashlib
import hmac
import secrets
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from backend.app.core.config import settings

# Explicit, documented Argon2id parameters following OWASP recommendations:
# - type: Argon2id (hybrid version resistant to side-channel and GPU cracking)
# - time_cost (t): 3 iterations
# - memory_cost (m): 65536 KiB (64 MiB)
# - parallelism (p): 4 concurrent threads
# - hash_len: 32 bytes (256-bit output)
# - salt_len: 16 bytes (128-bit CSPRNG salt generated automatically per hash)
ARGON2_TIME_COST = 3
ARGON2_MEMORY_COST = 65536  # 64 MiB
ARGON2_PARALLELISM = 4
ARGON2_HASH_LEN = 32
ARGON2_SALT_LEN = 16

_password_hasher = PasswordHasher(
    time_cost=ARGON2_TIME_COST,
    memory_cost=ARGON2_MEMORY_COST,
    parallelism=ARGON2_PARALLELISM,
    hash_len=ARGON2_HASH_LEN,
    salt_len=ARGON2_SALT_LEN,
    type=Type.ID,
)


def hash_password(password: str) -> str:
    """Hash password using Argon2id with explicit OWASP parameters and unique salt."""
    if not isinstance(password, str):
        raise TypeError("Password must be a string.")
    return _password_hasher.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Verify password against stored Argon2id hash.

    Strictly requires an Argon2id hash. Never falls back to scrypt or other algorithms.
    Safely handles malformed hashes, returning False without raising exceptions.
    """
    if not isinstance(plain_password, str) or not isinstance(hashed_password, str):
        return False
    if not hashed_password.startswith("$argon2id$"):
        return False
    try:
        return _password_hasher.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError, VerificationError):
        return False
    except Exception:
        return False


def generate_session_token() -> str:
    """Generate a 256-bit cryptographically secure raw session token for the cookie."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """Compute SHA-256 hash of a session token for secure database storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token(session_token: str | None = None) -> str:
    """Create a signed, session-bound double-submit CSRF token."""
    nonce = secrets.token_urlsafe(32)
    message = f"mymoney-csrf:{nonce}:{session_token or ''}".encode("utf-8")
    signature = hmac.new(
        settings.get_auth_csrf_hmac_secret().encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()
    return f"{nonce}.{signature}"


def verify_csrf_token(
    header_token: str | None,
    cookie_token: str | None,
    session_token: str | None = None,
) -> bool:
    """Require matching header/cookie values and a valid server signature."""
    if (
        not isinstance(header_token, str)
        or not isinstance(cookie_token, str)
        or not header_token
        or not cookie_token
        or len(header_token) > 256
        or len(cookie_token) > 256
        or not header_token.isascii()
        or not cookie_token.isascii()
    ):
        return False
    if not hmac.compare_digest(header_token, cookie_token):
        return False
    try:
        nonce, provided_signature = cookie_token.rsplit(".", 1)
    except ValueError:
        return False
    if not nonce or len(nonce) > 128:
        return False

    message = f"mymoney-csrf:{nonce}:{session_token or ''}".encode("utf-8")
    expected_signature = hmac.new(
        settings.get_auth_csrf_hmac_secret().encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_signature, provided_signature)


def generate_otp_code() -> str:
    """Generate a 6-digit numeric OTP code."""
    return f"{secrets.randbelow(900000) + 100000}"


def compute_otp_hmac(user_id: str, code: str) -> str:
    """Compute server-secret HMAC-SHA256 for a 6-digit OTP code."""
    msg = f"{user_id}:{code}".encode("utf-8")
    return hmac.new(settings.OTP_HMAC_SECRET.encode("utf-8"), msg, hashlib.sha256).hexdigest()


def verify_otp_hmac(user_id: str, code: str, stored_hmac: str) -> bool:
    """Verify OTP code using constant-time comparison."""
    computed = compute_otp_hmac(user_id, code)
    return hmac.compare_digest(computed, stored_hmac)


def generate_reset_token() -> str:
    """Generate a 256-bit secure token for password reset."""
    return secrets.token_urlsafe(32)


def hash_reset_token(token: str) -> str:
    """Compute SHA-256 hash of a password reset token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

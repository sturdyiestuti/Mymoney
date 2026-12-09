import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass

PASSWORD_HASH_ENV = "MYMONEY_OWNER_PASSWORD_HASH"
SESSION_SECRET_ENV = "MYMONEY_SESSION_SECRET"
SESSION_COOKIE_NAME = "mymoney_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
PASSWORD_HASH_ITERATIONS = 600_000
_MIN_PASSWORD_HASH_ITERATIONS = PASSWORD_HASH_ITERATIONS
_MAX_PASSWORD_HASH_ITERATIONS = 2_000_000


@dataclass(frozen=True)
class AuthConfig:
    password_hash: str
    session_secret: bytes


def _password_hash_parts(encoded):
    if not isinstance(encoded, str):
        raise ValueError("Invalid password hash")
    parts = encoded.split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2_sha256":
        raise ValueError("Invalid password hash")
    try:
        iterations = int(parts[1])
        salt = bytes.fromhex(parts[2])
        digest = bytes.fromhex(parts[3])
    except ValueError as exc:
        raise ValueError("Invalid password hash") from exc
    if not _MIN_PASSWORD_HASH_ITERATIONS <= iterations <= _MAX_PASSWORD_HASH_ITERATIONS:
        raise ValueError("Invalid password hash")
    if len(salt) != 16 or len(digest) != hashlib.sha256().digest_size:
        raise ValueError("Invalid password hash")
    return iterations, salt, digest


def load_auth_config(environ=None):
    values = os.environ if environ is None else environ
    encoded_hash = values.get(PASSWORD_HASH_ENV, "").strip()
    secret = values.get(SESSION_SECRET_ENV, "").encode("utf-8")
    if not encoded_hash or len(secret) < 32:
        return None
    try:
        _password_hash_parts(encoded_hash)
    except ValueError:
        return None
    return AuthConfig(encoded_hash, secret)


def verify_owner_password(password, encoded_hash):
    if not isinstance(password, str):
        return False
    try:
        iterations, salt, expected = _password_hash_parts(encoded_hash)
    except ValueError:
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def create_session_cookie(secret, now=None):
    issued_at = int(time.time() if now is None else now)
    expires_at = issued_at + SESSION_TTL_SECONDS
    csrf_token = secrets.token_urlsafe(32)
    payload = f"{expires_at}.{csrf_token}".encode("ascii")
    encoded = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    signature = hmac.new(secret, encoded.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{encoded}.{signature}", csrf_token


def read_session_csrf(cookie_value, secret, now=None):
    if not isinstance(cookie_value, str) or len(cookie_value) > 512:
        return None
    try:
        encoded, signature = cookie_value.rsplit(".", 1)
        expected = hmac.new(secret, encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        padded = encoded + "=" * (-len(encoded) % 4)
        payload = base64.urlsafe_b64decode(padded.encode("ascii")).decode("ascii")
        expires_text, csrf_token = payload.split(".", 1)
        expires_at = int(expires_text)
    except (ValueError, UnicodeError):
        return None
    current_time = int(time.time() if now is None else now)
    if expires_at <= current_time or expires_at > current_time + SESSION_TTL_SECONDS + 60:
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", csrf_token):
        return None
    return csrf_token


def verify_csrf_token(expected, supplied):
    return (
        isinstance(expected, str)
        and isinstance(supplied, str)
        and len(supplied) <= 128
        and hmac.compare_digest(expected, supplied)
    )


class LoginAttemptLimiter:
    def __init__(self, limit=5, window_seconds=900, max_clients=4096):
        self.limit = limit
        self.window_seconds = window_seconds
        self.max_clients = max_clients
        self._attempts = {}
        self._lock = threading.Lock()

    def allow(self, client, now=None):
        current_time = time.monotonic() if now is None else now
        cutoff = current_time - self.window_seconds
        with self._lock:
            self._attempts = {
                key: [stamp for stamp in stamps if stamp > cutoff]
                for key, stamps in self._attempts.items()
                if any(stamp > cutoff for stamp in stamps)
            }
            stamps = self._attempts.get(client, [])
            if len(stamps) >= self.limit:
                return False
            if client not in self._attempts and len(self._attempts) >= self.max_clients:
                return False
            stamps.append(current_time)
            self._attempts[client] = stamps
            return True

    def reset(self, client):
        with self._lock:
            self._attempts.pop(client, None)

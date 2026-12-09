"""Database-free tests for login, cookies, CSRF, and session lifecycle."""

import uuid
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie

import pytest
from fastapi import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from backend.app.api.auth import (
    csrf_token as csrf_endpoint,
    get_current_user,
    login,
    logout,
    me,
)
from backend.app.main import app
from backend.app.core.config import ConfigurationError, settings
from backend.app.core.security import (
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    verify_csrf_token,
)
from backend.app.models import User, UserSession
from backend.app.schemas.auth import LoginRequest
from backend.app.services.rate_limit import (
    LOGIN_IDENTIFIER_SCOPE,
    LOGIN_IP_SCOPE,
    LOGIN_IP_POLICY,
    LOGIN_IDENTIFIER_POLICY,
    RateLimitExceeded,
)
from backend.app.services.sessions import (
    CSRF_COOKIE_NAME,
    SESSION_ABSOLUTE_TTL,
    SESSION_COOKIE_NAME,
    SESSION_IDLE_TTL,
    SessionAuthenticationError,
    revoke_user_sessions,
    validate_session,
)

CSRF_SECRET = "test-csrf-hmac-secret-long-enough-for-testing"
PASSWORD = "CorrectHorseBatteryStaple_123!"
NOW = datetime(2026, 12, 1, 13, tzinfo=timezone.utc)


def test_login_session_and_csrf_routes_are_mounted():
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/auth/csrf"]
    assert "post" in paths["/api/auth/login"]
    assert "get" in paths["/api/auth/me"]
    assert "post" in paths["/api/auth/logout"]


class _Result:
    def __init__(self, value):
        self.value = value

    def one_or_none(self):
        return self.value


class _Transaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            self.session.stored_sessions.extend(self.session.pending_sessions)
        self.session.pending_sessions.clear()
        return False


class _FakeSession:
    def __init__(self, *, account_row=None, scalar_values=(), stored_sessions=()):
        self.account_row = account_row
        self.scalar_values = list(scalar_values)
        self.stored_sessions = list(stored_sessions)
        self.pending_sessions = []

    async def execute(self, statement):
        return _Result(self.account_row)

    async def rollback(self):
        return None

    def begin(self):
        return _Transaction(self)

    async def scalar(self, statement):
        if not self.scalar_values:
            raise AssertionError("Unexpected scalar query in mocked session.")
        return self.scalar_values.pop(0)

    async def scalars(self, statement):
        if not self.scalar_values:
            raise AssertionError("Unexpected scalar collection query in mocked session.")
        return self.scalar_values.pop(0)

    def add(self, value):
        self.pending_sessions.append(value)

    async def flush(self):
        return None


class _FakeRateLimiter:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def check_and_record(self, scope, subject, policy):
        self.calls.append((scope, subject, policy))
        if self.error is not None:
            raise self.error


def _request(*, cookies=None, csrf_header=None, client_ip="203.0.113.8", forwarded="198.51.100.44"):
    headers = []
    if cookies:
        cookie_header = "; ".join(f"{key}={value}" for key, value in cookies.items())
        headers.append((b"cookie", cookie_header.encode("latin-1")))
    if csrf_header is not None:
        headers.append((b"x-csrf-token", csrf_header.encode("latin-1")))
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode("latin-1")))
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/auth",
            "raw_path": b"/api/auth",
            "query_string": b"",
            "headers": headers,
            "client": (client_ip, 41234),
            "server": ("testserver", 80),
        }
    )


def _user(password_hash, *, verified=True, active=True, demo=False):
    return User(
        id=uuid.uuid4(),
        username="test_user",
        email="user@example.com",
        hashed_password=password_hash,
        is_verified=verified,
        is_active=active,
        is_demo=demo,
    )


def _session_row(user_id, token, *, idle_expires_at, absolute_expires_at, revoked_at=None):
    return UserSession(
        id=uuid.uuid4(),
        user_id=user_id,
        session_token_hash=hash_session_token(token),
        last_active_at=NOW - timedelta(hours=1),
        idle_expires_at=idle_expires_at,
        absolute_expires_at=absolute_expires_at,
        revoked_at=revoked_at,
    )


def _csrf_request(monkeypatch, session_token=None):
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    csrf = generate_csrf_token(session_token)
    cookies = {CSRF_COOKIE_NAME: csrf}
    if session_token:
        cookies[SESSION_COOKIE_NAME] = session_token
    return _request(cookies=cookies, csrf_header=csrf), csrf


@pytest.fixture(scope="module")
def password_hash():
    return hash_password(PASSWORD)


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", ["TEST_USER", "USER@EXAMPLE.COM"])
async def test_username_and_email_login_issue_hashed_session(
    monkeypatch,
    password_hash,
    identifier,
):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    user = _user(password_hash)
    row = (
        user.id,
        user.username,
        user.email,
        user.hashed_password,
        user.is_verified,
        user.is_active,
        user.is_demo,
    )
    session = _FakeSession(account_row=row, scalar_values=[user])
    limiter = _FakeRateLimiter()
    request, _ = _csrf_request(monkeypatch)
    response = Response()

    login_response = await login(
        LoginRequest(username_or_email=identifier, password=PASSWORD),
        request,
        response,
        session,
        limiter,
    )

    assert login_response.user.user_id == user.id
    assert login_response.user.username == user.username
    assert login_response.user.email == user.email
    assert login_response.user.is_verified is True
    assert len(session.stored_sessions) == 1
    stored = session.stored_sessions[0]
    assert stored.idle_expires_at == NOW + SESSION_IDLE_TTL
    assert stored.absolute_expires_at == NOW + SESSION_ABSOLUTE_TTL
    cookies = response.headers.getlist("set-cookie")
    session_cookie = next(value for value in cookies if value.startswith(SESSION_COOKIE_NAME))
    csrf_cookie = next(value for value in cookies if value.startswith(CSRF_COOKIE_NAME))
    token = SimpleCookie(session_cookie)[SESSION_COOKIE_NAME].value
    assert stored.session_token_hash == hash_session_token(token)
    assert token not in stored.session_token_hash
    assert token not in login_response.model_dump_json()
    assert "httponly" in session_cookie.lower()
    assert "secure" in session_cookie.lower()
    assert "samesite=lax" in session_cookie.lower()
    assert "path=/" in session_cookie.lower()
    assert "domain=" not in session_cookie.lower()
    assert "httponly" not in csrf_cookie.lower()
    assert "secure" in csrf_cookie.lower()
    assert "samesite=lax" in csrf_cookie.lower()
    assert "path=/" in csrf_cookie.lower()
    assert "domain=" not in csrf_cookie.lower()
    assert [call[0] for call in limiter.calls] == [
        LOGIN_IP_SCOPE,
        LOGIN_IDENTIFIER_SCOPE,
    ]
    assert limiter.calls[0][1] == "203.0.113.8"
    assert limiter.calls[0][2] == LOGIN_IP_POLICY
    assert limiter.calls[1][1] == identifier.casefold()
    assert limiter.calls[1][2] == LOGIN_IDENTIFIER_POLICY


@pytest.mark.asyncio
async def test_local_http_can_disable_secure_cookie_only_in_local_environment(
    monkeypatch,
    password_hash,
):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    user = _user(password_hash)
    session = _FakeSession(
        account_row=(
            user.id,
            user.username,
            user.email,
            user.hashed_password,
            user.is_verified,
            user.is_active,
            user.is_demo,
        ),
        scalar_values=[user],
    )
    request, _ = _csrf_request(monkeypatch)
    response = Response()

    await login(
        LoginRequest(username_or_email=user.email, password=PASSWORD),
        request,
        response,
        session,
        _FakeRateLimiter(),
    )

    session_cookie = next(
        value
        for value in response.headers.getlist("set-cookie")
        if value.startswith(SESSION_COOKIE_NAME)
    )
    assert "secure" not in session_cookie.lower()


def test_cookie_secure_cannot_be_disabled_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    with pytest.raises(ConfigurationError):
        settings.get_session_cookie_secure()

    monkeypatch.delenv("SESSION_COOKIE_SECURE")
    assert settings.get_session_cookie_secure() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verified", "active", "demo"),
    [(True, True, False), (False, True, False), (True, False, False), (True, True, True)],
)
async def test_incorrect_unknown_unverified_and_disabled_login_are_generic(
    monkeypatch,
    password_hash,
    verified,
    active,
    demo,
):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    monkeypatch.setattr(
        "backend.app.services.sessions.hash_password",
        lambda value: "$argon2id$dummy-hash",
    )
    user = _user(password_hash, verified=verified, active=active, demo=demo)
    row = (
        user.id,
        user.username,
        user.email,
        user.hashed_password,
        user.is_verified,
        user.is_active,
        user.is_demo,
    )
    request, _ = _csrf_request(monkeypatch)
    with pytest.raises(HTTPException) as error:
        await login(
            LoginRequest(
                username_or_email=user.username,
                password=PASSWORD if not verified or not active or demo else "wrong-password",
            ),
            request,
            Response(),
            _FakeSession(account_row=row),
            _FakeRateLimiter(),
        )
    assert error.value.status_code == 401
    assert error.value.detail == "Invalid username/email or password."

    with pytest.raises(HTTPException) as unknown_error:
        await login(
            LoginRequest(username_or_email="unknown_user", password="wrong-password"),
            request,
            Response(),
            _FakeSession(account_row=None),
            _FakeRateLimiter(),
        )
    assert unknown_error.value.status_code == 401
    assert unknown_error.value.detail == error.value.detail


@pytest.mark.asyncio
async def test_login_rate_limit_uses_direct_ip_and_rejects_before_lookup(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    request, _ = _csrf_request(monkeypatch)
    limiter = _FakeRateLimiter(error=RateLimitExceeded(timedelta(minutes=1)))

    with pytest.raises(HTTPException) as error:
        await login(
            LoginRequest(username_or_email="user@example.com", password=PASSWORD),
            request,
            Response(),
            _FakeSession(),
            limiter,
        )

    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"] == "60"
    assert limiter.calls == [(LOGIN_IP_SCOPE, "203.0.113.8", LOGIN_IP_POLICY)]


@pytest.mark.asyncio
async def test_login_requires_csrf_header_and_cookie(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)

    with pytest.raises(HTTPException) as error:
        await login(
            LoginRequest(username_or_email="user@example.com", password=PASSWORD),
            _request(),
            Response(),
            _FakeSession(),
            _FakeRateLimiter(),
        )
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_csrf_tokens_are_signed_and_bound_to_the_session(monkeypatch):
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    token = generate_csrf_token("session-token")
    assert verify_csrf_token(token, token, "session-token")
    assert not verify_csrf_token(token, token, "different-session")
    assert not verify_csrf_token(token, "other-token", "session-token")
    assert not verify_csrf_token(None, token, "session-token")


@pytest.mark.asyncio
async def test_csrf_endpoint_issues_no_store_cookie(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    request = _request()
    response = Response()

    result = await csrf_endpoint(request, response)

    cookie = response.headers.getlist("set-cookie")[0]
    assert result.csrf_token
    assert result.csrf_token in cookie
    assert "httponly" not in cookie.lower()
    assert "samesite=lax" in cookie.lower()
    assert "path=/" in cookie.lower()
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_get_me_refreshes_sliding_expiry_without_exceeding_absolute(
    monkeypatch,
):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("SESSION_COOKIE_SECURE", raising=False)
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    token = "valid-session-token"
    user = _user("stored-hash")
    absolute_expires_at = NOW + timedelta(days=10)
    stored = _session_row(
        user.id,
        token,
        idle_expires_at=NOW + timedelta(days=1),
        absolute_expires_at=absolute_expires_at,
    )
    request = _request(cookies={SESSION_COOKIE_NAME: token}, forwarded=None)
    response = Response()

    safe_user = await get_current_user(
        request,
        response,
        _FakeSession(scalar_values=[stored, user]),
    )
    me_response = await me(safe_user)

    assert stored.last_active_at == NOW
    assert stored.idle_expires_at == absolute_expires_at
    assert stored.absolute_expires_at == absolute_expires_at
    assert me_response.user_id == user.id
    assert me_response.username == user.username
    assert me_response.email == user.email
    assert me_response.is_verified is True
    assert not hasattr(me_response, "hashed_password")
    session_cookie = response.headers.getlist("set-cookie")[0]
    assert SESSION_COOKIE_NAME in session_cookie
    assert "secure" in session_cookie.lower()


@pytest.mark.asyncio
async def test_sliding_expiry_extends_to_fourteen_days_when_absolute_allows(
    monkeypatch,
):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    token = "sliding-session-token"
    user = _user("stored-hash")
    stored = _session_row(
        user.id,
        token,
        idle_expires_at=NOW + timedelta(days=1),
        absolute_expires_at=NOW + SESSION_ABSOLUTE_TTL,
    )

    await validate_session(
        token,
        _FakeSession(scalar_values=[stored, user]),
    )

    assert stored.last_active_at == NOW
    assert stored.idle_expires_at == NOW + SESSION_IDLE_TTL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("revoked_at", "idle_offset", "absolute_offset"),
    [
        (NOW, timedelta(days=1), timedelta(days=2)),
        (None, -timedelta(seconds=1), timedelta(days=2)),
        (None, timedelta(days=1), -timedelta(seconds=1)),
    ],
)
async def test_get_me_rejects_revoked_idle_expired_and_absolute_expired_sessions(
    monkeypatch,
    revoked_at,
    idle_offset,
    absolute_offset,
):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    token = "expired-session-token"
    user_id = uuid.uuid4()
    stored = _session_row(
        user_id,
        token,
        idle_expires_at=NOW + idle_offset,
        absolute_expires_at=NOW + absolute_offset,
        revoked_at=revoked_at,
    )

    with pytest.raises(HTTPException) as error:
        await get_current_user(
            _request(cookies={SESSION_COOKIE_NAME: token}, forwarded=None),
            Response(),
            _FakeSession(scalar_values=[stored]),
        )
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_get_me_rejects_and_revokes_a_demo_account_session(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    token = "demo-session-token"
    user = _user("stored-password-hash", demo=True)
    stored = _session_row(
        user.id,
        token,
        idle_expires_at=NOW + timedelta(days=1),
        absolute_expires_at=NOW + timedelta(days=2),
    )

    with pytest.raises(HTTPException) as error:
        await get_current_user(
            _request(cookies={SESSION_COOKIE_NAME: token}, forwarded=None),
            Response(),
            _FakeSession(scalar_values=[stored, user]),
        )

    assert error.value.status_code == 401
    assert stored.revoked_at == NOW


@pytest.mark.asyncio
async def test_session_token_rotates_on_reauthentication_and_old_token_stops_working(
    monkeypatch,
    password_hash,
):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    user = _user(password_hash)
    old_token = generate_session_token()
    absolute_expiry = NOW + timedelta(days=20)
    old_session = _session_row(
        user.id,
        old_token,
        idle_expires_at=NOW + timedelta(days=4),
        absolute_expires_at=absolute_expiry,
    )
    row = (
        user.id,
        user.username,
        user.email,
        user.hashed_password,
        user.is_verified,
        user.is_active,
        user.is_demo,
    )
    request, _ = _csrf_request(monkeypatch, old_token)
    response = Response()
    session = _FakeSession(
        account_row=row,
        scalar_values=[user, old_session],
        stored_sessions=[old_session],
    )

    issued = await login(
        LoginRequest(username_or_email=user.username, password=PASSWORD),
        request,
        response,
        session,
        _FakeRateLimiter(),
    )

    new_token = SimpleCookie(
        next(
            value
            for value in response.headers.getlist("set-cookie")
            if value.startswith(SESSION_COOKIE_NAME)
        )
    )[SESSION_COOKIE_NAME].value
    assert new_token != old_token
    assert old_session.session_token_hash == hash_session_token(new_token)
    assert old_session.session_token_hash != hash_session_token(old_token)
    assert old_session.absolute_expires_at == absolute_expiry
    assert old_session.idle_expires_at == NOW + SESSION_IDLE_TTL
    with pytest.raises(SessionAuthenticationError):
        await validate_session(old_token, _FakeSession(scalar_values=[None]))


@pytest.mark.asyncio
async def test_logout_revokes_and_clears_cookies_then_is_idempotent(monkeypatch):
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    token = "token-to-revoke"
    csrf = generate_csrf_token(token)
    stored = _session_row(
        uuid.uuid4(),
        token,
        idle_expires_at=NOW + SESSION_IDLE_TTL,
        absolute_expires_at=NOW + SESSION_ABSOLUTE_TTL,
    )
    first_response = Response()
    result = await logout(
        _request(
            cookies={
                SESSION_COOKIE_NAME: token,
                CSRF_COOKIE_NAME: csrf,
            },
            csrf_header=csrf,
            forwarded=None,
        ),
        first_response,
        _FakeSession(scalar_values=[stored]),
    )

    assert result.status_code == 204
    assert stored.revoked_at == NOW
    deletion_headers = first_response.headers.getlist("set-cookie")
    assert any(value.startswith(SESSION_COOKIE_NAME) and "max-age=0" in value.lower() for value in deletion_headers)
    assert any(value.startswith(CSRF_COOKIE_NAME) and "max-age=0" in value.lower() for value in deletion_headers)
    assert all("path=/" in value.lower() and "samesite=lax" in value.lower() for value in deletion_headers)
    assert all("secure" not in value.lower() for value in deletion_headers)

    repeated = await logout(_request(forwarded=None), Response(), _FakeSession())
    assert repeated.status_code == 204

    with pytest.raises(SessionAuthenticationError):
        await validate_session(token, _FakeSession(scalar_values=[stored]))


@pytest.mark.asyncio
async def test_logout_rejects_missing_or_invalid_csrf_when_session_cookie_exists(monkeypatch):
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "false")
    monkeypatch.setenv("AUTH_CSRF_HMAC_SECRET", CSRF_SECRET)
    with pytest.raises(HTTPException) as error:
        await logout(
            _request(cookies={SESSION_COOKIE_NAME: "current-session"}, forwarded=None),
            Response(),
            _FakeSession(),
        )
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_revoke_user_sessions_supports_password_change_transactions(monkeypatch):
    monkeypatch.setattr("backend.app.services.sessions._utc_now", lambda: NOW)
    user_id = uuid.uuid4()
    active = _session_row(
        user_id,
        "active",
        idle_expires_at=NOW + timedelta(days=1),
        absolute_expires_at=NOW + timedelta(days=2),
    )
    already_revoked = _session_row(
        user_id,
        "revoked",
        idle_expires_at=NOW + timedelta(days=1),
        absolute_expires_at=NOW + timedelta(days=2),
        revoked_at=NOW - timedelta(days=1),
    )
    session = _FakeSession(scalar_values=[[active]])

    await revoke_user_sessions(user_id, session)

    assert active.revoked_at == NOW
    assert already_revoked.revoked_at == NOW - timedelta(days=1)

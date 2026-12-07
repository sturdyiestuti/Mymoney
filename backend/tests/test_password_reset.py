"""Database-free tests for password-reset routes and service behavior."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import BackgroundTasks, HTTPException

from backend.app.api.auth import forgot_password, reset_password as reset_password_endpoint
from backend.app.core.security import hash_reset_token, verify_password
from backend.app.models import PasswordResetToken, User, UserSession
from backend.app.schemas.auth import (
    ForgotPasswordRequest,
    ResetPasswordRequest,
)
from backend.app.services.email import (
    EmailDeliveryError,
    MockEmailService,
    ResendEmailService,
)
from backend.app.services.password_reset import (
    InvalidPasswordResetError,
    reset_password as reset_password_service,
)
from backend.app.services.rate_limit import (
    PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
    PASSWORD_RESET_REQUEST_IP_SCOPE,
    PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
    PASSWORD_RESET_SUBMIT_IP_SCOPE,
    RateLimitExceeded,
)

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
RESET_CODE = "r" * 43


class _Database:
    def __init__(self, user=None, tokens=None, sessions=None):
        self.user = user
        self.tokens = list(tokens or [])
        self.sessions = list(sessions or [])
        self.lock = asyncio.Lock()
        self.next_token_id = 1


class _Transaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        await self.session.database.lock.acquire()
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            for record in self.session.pending:
                if isinstance(record, PasswordResetToken):
                    self.session.database.tokens.append(record)
            self.session.pending.clear()
        self.session.database.lock.release()
        return False


class _FakeSession:
    def __init__(self, database):
        self.database = database
        self.pending = []

    def begin(self):
        return _Transaction(self)

    def add(self, record):
        self.pending.append(record)

    async def flush(self):
        for record in self.pending:
            if isinstance(record, PasswordResetToken) and record.id is None:
                record.id = self.database.next_token_id
                self.database.next_token_id += 1

    async def scalar(self, statement):
        entity = statement.column_descriptions[0]["entity"]
        if entity is User:
            user = self.database.user
            if user is not None:
                filters = str(statement)
                if "users.email" in filters and user.email:
                    return user
            return None
        if entity is PasswordResetToken:
            active = [
                token for token in self.database.tokens
                if token.used_at is None
            ]
            return active[-1] if active else None
        raise AssertionError(f"Unexpected scalar query for {entity!r}")

    async def scalars(self, statement):
        entity = statement.column_descriptions[0]["entity"]
        if entity is PasswordResetToken:
            return [
                token for token in self.database.tokens
                if token.used_at is None
            ]
        if entity is UserSession:
            return [
                item for item in self.database.sessions
                if item.revoked_at is None
            ]
        raise AssertionError(f"Unexpected scalar collection query for {entity!r}")


class _FakeRateLimiter:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def check_and_record(self, scope, subject, policy):
        self.calls.append((scope, subject, policy))
        if self.error is not None:
            raise self.error


class _FailingEmailService(MockEmailService):
    async def send_password_reset_email(self, to_email, username, reset_code):
        raise EmailDeliveryError("delivery unavailable")


def _request(host="203.0.113.20"):
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers={"x-forwarded-for": "198.51.100.77"},
    )


def _user(*, email="user@example.com", verified=True, active=True, demo=False):
    return User(
        id=uuid.uuid4(),
        username="test_user",
        email=email,
        hashed_password="$argon2id$old-hash",
        is_verified=verified,
        is_active=active,
        is_demo=demo,
    )


def _reset_token(user, code=RESET_CODE, *, expires_at=None, attempts_left=3, used_at=None):
    return PasswordResetToken(
        id=1,
        user_id=user.id,
        token_hash=hash_reset_token(code),
        attempts_left=attempts_left,
        expires_at=expires_at or NOW + timedelta(minutes=15),
        used_at=used_at,
    )


def _reset_payload(email="user@example.com", code=RESET_CODE, password="NewSecure123!"):
    return ResetPasswordRequest(
        email=email,
        reset_code=code,
        new_password=password,
    )


async def _call_forgot_password(payload, request, session, email_service, limiter):
    background_tasks = BackgroundTasks()
    response = await forgot_password(
        payload,
        request,
        background_tasks,
        session,
        email_service,
        limiter,
    )
    return response, background_tasks


@pytest.mark.asyncio
async def test_forgot_password_known_and_unknown_accounts_have_identical_response(
    monkeypatch,
):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    monkeypatch.setattr(
        "backend.app.services.password_reset.generate_reset_token",
        lambda: RESET_CODE,
    )
    email_service = MockEmailService()
    limiter = _FakeRateLimiter()
    known_user = _user()
    known_db = _Database(user=known_user)
    unknown_db = _Database()

    known_response, known_tasks = await _call_forgot_password(
        ForgotPasswordRequest(email=known_user.email),
        _request(),
        _FakeSession(known_db),
        email_service,
        limiter,
    )
    unknown_response, unknown_tasks = await _call_forgot_password(
        ForgotPasswordRequest(email="missing@example.com"),
        _request(),
        _FakeSession(unknown_db),
        email_service,
        limiter,
    )

    assert known_response == unknown_response
    assert known_response.message.startswith("If an account exists")
    assert "does not confirm delivery" in known_response.message
    assert len(known_db.tokens) == 1
    assert known_db.tokens[0].token_hash == hash_reset_token(RESET_CODE)
    assert RESET_CODE not in known_db.tokens[0].token_hash
    assert known_db.tokens[0].expires_at == NOW + timedelta(minutes=15)
    assert email_service.sent_messages == []
    await known_tasks()
    await unknown_tasks()
    assert email_service.sent_messages == [{
        "to": known_user.email,
        "username": known_user.username,
        "reset_code": RESET_CODE,
    }]
    assert known_response.model_dump_json().find(RESET_CODE) == -1
    assert [call[0] for call in limiter.calls] == [
        PASSWORD_RESET_REQUEST_IP_SCOPE,
        PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
        PASSWORD_RESET_REQUEST_IP_SCOPE,
        PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
    ]
    assert limiter.calls[0][1] == "203.0.113.20"
    assert limiter.calls[0][2].max_requests == 20
    assert limiter.calls[0][2].window == timedelta(hours=1)
    assert limiter.calls[1][1] == known_user.email
    assert limiter.calls[1][2].max_requests == 5
    assert limiter.calls[1][2].window == timedelta(days=1)
    assert limiter.calls[1][2].cooldown == timedelta(seconds=60)


@pytest.mark.asyncio
async def test_forgot_password_rotates_old_tokens_and_rejects_demo_or_unverified_users(
    monkeypatch,
):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    monkeypatch.setattr(
        "backend.app.services.password_reset.generate_reset_token",
        lambda: RESET_CODE,
    )
    user = _user()
    old_token = _reset_token(user, "o" * 43)
    database = _Database(user=user, tokens=[old_token])
    response, background_tasks = await _call_forgot_password(
        ForgotPasswordRequest(email=user.email),
        _request(),
        _FakeSession(database),
        MockEmailService(),
        _FakeRateLimiter(),
    )
    await background_tasks()

    assert old_token.used_at == NOW
    assert len(database.tokens) == 2
    assert database.tokens[-1].token_hash == hash_reset_token(RESET_CODE)

    for ineligible in (
        _user(verified=False),
        _user(active=False),
        _user(demo=True),
    ):
        email_service = MockEmailService()
        response, background_tasks = await _call_forgot_password(
            ForgotPasswordRequest(email=ineligible.email),
            _request(),
            _FakeSession(_Database(user=ineligible)),
            email_service,
            _FakeRateLimiter(),
        )
        await background_tasks()
        assert response.message.startswith("If an account exists")
        assert email_service.sent_messages == []


@pytest.mark.asyncio
async def test_missing_resend_credentials_fail_before_account_lookup(monkeypatch):
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    with pytest.raises(HTTPException) as error:
        await _call_forgot_password(
            ForgotPasswordRequest(email="user@example.com"),
            _request(),
            _FakeSession(_Database(user=_user())),
            ResendEmailService(),
            _FakeRateLimiter(),
        )
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_delivery_failure_keeps_generic_response_and_never_logs_reset_code(
    monkeypatch,
    caplog,
):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    monkeypatch.setattr(
        "backend.app.services.password_reset.generate_reset_token",
        lambda: RESET_CODE,
    )
    database = _Database(user=_user())
    response, background_tasks = await _call_forgot_password(
        ForgotPasswordRequest(email="user@example.com"),
        _request(),
        _FakeSession(database),
        _FailingEmailService(),
        _FakeRateLimiter(),
    )
    await background_tasks()

    assert response.message.startswith("If an account exists")
    assert database.tokens[0].used_at is None
    assert database.tokens[0].token_hash == hash_reset_token(RESET_CODE)
    assert RESET_CODE not in caplog.text
    assert "Password-reset email delivery failed" in caplog.text


@pytest.mark.asyncio
async def test_valid_reset_hashes_password_consumes_token_and_revokes_sessions(
    monkeypatch,
):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    user = _user()
    token = _reset_token(user)
    sessions = [
        UserSession(
            user_id=user.id,
            session_token_hash=f"{index:064x}",
            idle_expires_at=NOW + timedelta(days=1),
            absolute_expires_at=NOW + timedelta(days=30),
        )
        for index in range(2)
    ]
    database = _Database(user=user, tokens=[token], sessions=sessions)
    limiter = _FakeRateLimiter()

    response = await reset_password_endpoint(
        _reset_payload(),
        _request(),
        _FakeSession(database),
        limiter,
    )

    assert response.message == "Password reset successfully. Please sign in again."
    assert user.hashed_password.startswith("$argon2id$")
    assert verify_password("NewSecure123!", user.hashed_password)
    assert user.hashed_password != "$argon2id$old-hash"
    assert token.used_at == NOW
    assert all(item.revoked_at == NOW for item in sessions)
    assert [call[0] for call in limiter.calls] == [
        PASSWORD_RESET_SUBMIT_IP_SCOPE,
        PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
    ]
    assert all(call[1] != "198.51.100.77" for call in limiter.calls)

    with pytest.raises(HTTPException) as reused_error:
        await reset_password_endpoint(
            _reset_payload(),
            _request(),
            _FakeSession(database),
            _FakeRateLimiter(),
        )
    assert reused_error.value.status_code == 400
    assert reused_error.value.detail == "The reset code is invalid or expired."


@pytest.mark.asyncio
async def test_wrong_code_decrements_attempts_then_exhausts_token(monkeypatch):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    user = _user()
    token = _reset_token(user)
    database = _Database(user=user, tokens=[token])

    for remaining_attempts in (2, 1, 0):
        with pytest.raises(HTTPException) as error:
            await reset_password_endpoint(
                _reset_payload(code="x" * 43),
                _request(),
                _FakeSession(database),
                _FakeRateLimiter(),
            )
        assert error.value.status_code == 400
        assert error.value.detail == "The reset code is invalid or expired."
        assert token.attempts_left == remaining_attempts

    assert token.used_at == NOW
    assert user.hashed_password == "$argon2id$old-hash"


@pytest.mark.parametrize(
    ("expires_at", "used_at", "attempts_left"),
    [
        (NOW - timedelta(seconds=1), None, 3),
        (NOW + timedelta(minutes=1), NOW - timedelta(seconds=1), 3),
        (NOW + timedelta(minutes=1), None, 0),
    ],
)
@pytest.mark.asyncio
async def test_expired_reused_and_exhausted_codes_are_rejected(
    monkeypatch,
    expires_at,
    used_at,
    attempts_left,
):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    user = _user()
    token = _reset_token(
        user,
        expires_at=expires_at,
        attempts_left=attempts_left,
        used_at=used_at,
    )
    with pytest.raises(HTTPException) as error:
        await reset_password_endpoint(
            _reset_payload(),
            _request(),
            _FakeSession(_Database(user=user, tokens=[token])),
            _FakeRateLimiter(),
        )
    assert error.value.status_code == 400
    assert error.value.detail == "The reset code is invalid or expired."


@pytest.mark.parametrize(
    "password",
    ["short", "onlyletters", " Leading123!", "Trailing123! "],
)
def test_reset_request_rejects_weak_passwords(password):
    with pytest.raises(ValueError):
        _reset_payload(password=password)


@pytest.mark.asyncio
async def test_reset_attempt_rate_limit_returns_retry_after():
    limiter = _FakeRateLimiter(error=RateLimitExceeded(timedelta(seconds=30)))
    with pytest.raises(HTTPException) as error:
        await reset_password_endpoint(
            _reset_payload(),
            _request(),
            _FakeSession(_Database(user=_user())),
            limiter,
        )
    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"] == "30"


@pytest.mark.asyncio
async def test_forgot_password_rate_limit_returns_generic_retry_response():
    limiter = _FakeRateLimiter(error=RateLimitExceeded(timedelta(minutes=1)))
    with pytest.raises(HTTPException) as error:
        await _call_forgot_password(
            ForgotPasswordRequest(email="user@example.com"),
            _request(),
            _FakeSession(_Database(user=_user())),
            MockEmailService(),
            limiter,
        )
    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"] == "60"


@pytest.mark.asyncio
async def test_concurrent_reset_attempts_only_allow_one_success(monkeypatch):
    monkeypatch.setattr("backend.app.services.password_reset._utc_now", lambda: NOW)
    user = _user()
    token = _reset_token(user)
    database = _Database(user=user, tokens=[token])

    async def submit():
        try:
            await reset_password_service(
                "user@example.com",
                RESET_CODE,
                "NewSecure123!",
                _request(),
                _FakeSession(database),
                _FakeRateLimiter(),
            )
        except Exception as error:
            return error
        return None

    outcomes = await asyncio.gather(submit(), submit())
    assert sum(outcome is None for outcome in outcomes) == 1, outcomes
    assert sum(isinstance(outcome, InvalidPasswordResetError) for outcome in outcomes) == 1, outcomes
    assert token.used_at == NOW
    assert user.hashed_password.startswith("$argon2id$")


@pytest.mark.asyncio
async def test_reset_endpoint_is_mounted_on_modular_app():
    from backend.app.main import app

    paths = app.openapi()["paths"]
    assert "post" in paths["/api/auth/forgot-password"]
    assert "post" in paths["/api/auth/reset-password"]

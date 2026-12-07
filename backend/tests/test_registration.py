"""Database-free route and service tests for registration and verification."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from backend.app.api.auth import register, resend_verification, verify_email
from backend.app.core.security import compute_otp_hmac, verify_password
from backend.app.main import app
from backend.app.models import EmailVerificationCode, Person, User
from backend.app.schemas.auth import (
    RegisterRequest,
    ResendVerificationRequest,
    VerifyEmailRequest,
)
from backend.app.services.email import (
    EmailDeliveryError,
    MockEmailService,
    ResendEmailService,
)
from backend.app.services.rate_limit import (
    REGISTRATION_SCOPE,
    VERIFICATION_EMAIL_SCOPE,
    PersistentRateLimiter,
    RateLimitExceeded,
)

OTP_SECRET = "registration-test-otp-secret-with-more-than-32-bytes"
NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


class _UniqueViolation(Exception):
    sqlstate = "23505"


class _FakeDatabase:
    def __init__(self):
        self.users: list[User] = []
        self.people: list[Person] = []
        self.codes: list[EmailVerificationCode] = []
        self.next_code_id = 1
        self.next_person_id = 1


class _Transaction:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_value, traceback):
        if exc_type is None:
            for record in self.session.pending:
                if isinstance(record, User):
                    self.session.database.users.append(record)
                elif isinstance(record, Person):
                    self.session.database.people.append(record)
                elif isinstance(record, EmailVerificationCode):
                    self.session.database.codes.append(record)
        self.session.pending.clear()
        return False


class _ScalarCollection:
    def __init__(self, items):
        self.items = items

    def __iter__(self):
        return iter(self.items)


class _FakeSession:
    def __init__(
        self,
        database=None,
        *,
        scalar_values=(),
        scalar_rows=(),
    ):
        self.database = database or _FakeDatabase()
        self.scalar_values = list(scalar_values)
        self.scalar_rows = list(scalar_rows)
        self.pending = []
        self._validated = set()

    def begin(self):
        return _Transaction(self)

    def add(self, record):
        self.pending.append(record)

    async def flush(self):
        for record in self.pending:
            record_id = id(record)
            if record_id in self._validated:
                continue
            if isinstance(record, User):
                username = record.username.casefold()
                email = record.email.casefold()
                if any(
                    user.username.casefold() == username
                    or user.email.casefold() == email
                    for user in self.database.users
                ):
                    raise IntegrityError("insert user", {}, _UniqueViolation())
                record.id = record.id or uuid.uuid4()
            elif isinstance(record, EmailVerificationCode):
                record.id = record.id or self.database.next_code_id
                self.database.next_code_id += 1
            elif isinstance(record, Person):
                record.id = record.id or self.database.next_person_id
                self.database.next_person_id += 1
            self._validated.add(record_id)

    async def scalar(self, statement):
        if not self.scalar_values:
            raise AssertionError("Unexpected scalar query in a mocked session.")
        return self.scalar_values.pop(0)

    async def scalars(self, statement):
        if not self.scalar_rows:
            raise AssertionError("Unexpected scalar collection query in a mocked session.")
        return _ScalarCollection(self.scalar_rows.pop(0))


class _FakeRateLimiter:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    async def check_and_record(self, scope, subject, policy):
        self.calls.append((scope, subject, policy))
        if self.error is not None:
            raise self.error


def _request(host="203.0.113.20", forwarded_for="198.51.100.77"):
    return SimpleNamespace(
        client=SimpleNamespace(host=host),
        headers={"x-forwarded-for": forwarded_for},
    )


def _user(*, email="user@example.com", username="test_user", verified=False):
    return User(
        id=uuid.uuid4(),
        username=username,
        email=email,
        hashed_password="unused",
        is_verified=verified,
        is_active=True,
        is_demo=False,
    )


def _code(user, code, *, expires_at=None, attempts_left=5, used_at=None):
    return EmailVerificationCode(
        id=1,
        user_id=user.id,
        code_hmac=compute_otp_hmac(str(user.id), code),
        attempts_left=attempts_left,
        expires_at=expires_at or NOW + timedelta(minutes=15),
        used_at=used_at,
    )


@pytest.mark.asyncio
async def test_successful_registration_hashes_password_and_stores_only_code_hmac(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr("backend.app.services.registration._utc_now", lambda: NOW)
    session = _FakeSession()
    email_service = MockEmailService()
    limiter = _FakeRateLimiter()

    response = await register(
        RegisterRequest(
            username="test_user",
            email="User@Example.com",
            password="SecurePass123!",
        ),
        _request(),
        session,
        email_service,
        limiter,
    )

    assert response.is_verified is False
    assert len(session.database.users) == 1
    user = session.database.users[0]
    assert [person.name for person in session.database.people] == ["SP", "NP", "PP"]
    assert all(person.user_id == user.id for person in session.database.people)
    assert len(session.database.codes) == 1
    stored_code = session.database.codes[0]
    sent_code = email_service.sent_messages[0]["code"]
    assert user.email == "user@example.com"
    assert user.hashed_password.startswith("$argon2id$")
    assert verify_password("SecurePass123!", user.hashed_password)
    assert stored_code.code_hmac == compute_otp_hmac(str(user.id), sent_code)
    assert sent_code not in stored_code.code_hmac
    assert stored_code.expires_at == NOW + timedelta(minutes=15)
    assert sent_code not in response.model_dump_json()
    assert limiter.calls[0][0:2] == (REGISTRATION_SCOPE, "203.0.113.20")
    assert limiter.calls[0][2].max_requests == 10
    assert limiter.calls[0][2].window == timedelta(hours=1)


@pytest.mark.asyncio
async def test_duplicate_username_and_email_conflicts_are_generic(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr(
        "backend.app.services.registration.hash_password",
        lambda password: "$argon2id$test-hash",
    )
    database = _FakeDatabase()
    email_service = MockEmailService()
    first_session = _FakeSession(database)
    await register(
        RegisterRequest(
            username="SomeUser",
            email="first@example.com",
            password="StrongPass123!",
        ),
        _request(),
        first_session,
        email_service,
        _FakeRateLimiter(),
    )

    for payload in (
        RegisterRequest(
            username="someuser",
            email="second@example.com",
            password="StrongPass123!",
        ),
        RegisterRequest(
            username="other",
            email="FIRST@example.com",
            password="StrongPass123!",
        ),
    ):
        with pytest.raises(HTTPException) as error:
            await register(
                payload,
                _request(),
                _FakeSession(database),
                email_service,
                _FakeRateLimiter(),
            )
        assert error.value.status_code == 409
        assert error.value.detail == "The username or email address cannot be registered."

    assert len(database.users) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"username": "valid_user", "email": "not-an-email", "password": "StrongPass123!"},
        {"username": "valid_user", "email": "a@example.com", "password": "password"},
    ],
)
def test_registration_rejects_invalid_email_and_weak_password(payload):
    with pytest.raises(ValueError):
        RegisterRequest.model_validate(payload)


def test_authentication_routes_are_mounted_only_on_modular_app():
    paths = app.openapi()["paths"]
    assert "post" in paths["/api/auth/register"]
    assert "post" in paths["/api/auth/verify-email"]
    assert "post" in paths["/api/auth/resend-verification"]


@pytest.mark.asyncio
async def test_correct_code_verifies_account_and_is_consumed(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr("backend.app.services.registration._utc_now", lambda: NOW)
    user = _user()
    code = "004218"
    verification = _code(user, code)
    session = _FakeSession(scalar_values=[user, verification])

    response = await verify_email(
        VerifyEmailRequest(email=user.email, code=code),
        session,
    )

    assert user.is_verified is True
    assert verification.used_at == NOW
    assert response.message == "Email verified successfully."


@pytest.mark.asyncio
async def test_wrong_codes_decrement_attempts_and_exhaust_after_five(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr("backend.app.services.registration._utc_now", lambda: NOW)
    user = _user()
    verification = _code(user, "123456")

    for remaining in (4, 3, 2, 1, 0):
        session = _FakeSession(scalar_values=[user, verification])
        with pytest.raises(HTTPException) as error:
            await verify_email(
                VerifyEmailRequest(email=user.email, code="654321"),
                session,
            )
        assert error.value.status_code == 400
        assert error.value.detail == "The verification code is invalid or expired."
        assert verification.attempts_left == remaining

    assert verification.used_at == NOW
    assert user.is_verified is False


@pytest.mark.parametrize(
    ("expires_at", "used_at"),
    [
        (NOW - timedelta(seconds=1), None),
        (NOW + timedelta(minutes=1), NOW - timedelta(seconds=1)),
    ],
)
@pytest.mark.asyncio
async def test_expired_and_reused_codes_are_rejected(monkeypatch, expires_at, used_at):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr("backend.app.services.registration._utc_now", lambda: NOW)
    user = _user()
    verification = _code(
        user,
        "333333",
        expires_at=expires_at,
        used_at=used_at,
    )

    with pytest.raises(HTTPException) as error:
        await verify_email(
            VerifyEmailRequest(email=user.email, code="333333"),
            _FakeSession(scalar_values=[user, verification]),
        )
    assert error.value.status_code == 400
    assert error.value.detail == "The verification code is invalid or expired."


@pytest.mark.asyncio
async def test_resend_rotates_code_and_uses_persistent_email_limits(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr("backend.app.services.registration._utc_now", lambda: NOW)
    user = _user()
    old_code = _code(user, "123456")
    session = _FakeSession(
        scalar_values=[user],
        scalar_rows=[[old_code]],
    )
    email_service = MockEmailService()
    limiter = _FakeRateLimiter()

    response = await resend_verification(
        ResendVerificationRequest(email=user.email),
        session,
        email_service,
        limiter,
    )

    sent_code = email_service.sent_messages[0]["code"]
    assert old_code.used_at == NOW
    assert len(session.database.codes) == 1
    assert session.database.codes[0].code_hmac == compute_otp_hmac(
        str(user.id),
        sent_code,
    )
    assert sent_code not in session.database.codes[0].code_hmac
    assert len(email_service.sent_messages) == 1
    assert response.message == (
        "If an unverified account exists, a verification email may be sent. "
        "This response does not confirm delivery."
    )
    assert limiter.calls[0][0:2] == (VERIFICATION_EMAIL_SCOPE, user.email)
    assert limiter.calls[0][2].max_requests == 5
    assert limiter.calls[0][2].window == timedelta(days=1)
    assert limiter.calls[0][2].cooldown == timedelta(seconds=60)


@pytest.mark.asyncio
async def test_resend_for_unknown_email_is_indistinguishable(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    email_service = MockEmailService()
    response = await resend_verification(
        ResendVerificationRequest(email="missing@example.com"),
        _FakeSession(scalar_values=[None]),
        email_service,
        _FakeRateLimiter(),
    )
    assert response.message.startswith("If an unverified account exists")
    assert email_service.sent_messages == []


@pytest.mark.asyncio
async def test_resend_rate_limit_returns_retry_after_without_account_lookup():
    limiter = _FakeRateLimiter(error=RateLimitExceeded(timedelta(seconds=60)))
    with pytest.raises(HTTPException) as error:
        await resend_verification(
            ResendVerificationRequest(email="user@example.com"),
            _FakeSession(),
            MockEmailService(),
            limiter,
        )
    assert error.value.status_code == 429
    assert error.value.headers["Retry-After"] == "60"


@pytest.mark.asyncio
async def test_missing_otp_secret_and_resend_credentials_fail_safely(monkeypatch):
    monkeypatch.delenv("OTP_HMAC_SECRET", raising=False)
    otp_failure_session = _FakeSession()
    with pytest.raises(HTTPException) as otp_error:
        await register(
            RegisterRequest(
                username="test_user",
                email="user@example.com",
                password="SecurePass123!",
            ),
            _request(),
            otp_failure_session,
            MockEmailService(),
            _FakeRateLimiter(),
        )
    assert otp_error.value.status_code == 503
    assert otp_failure_session.database.users == []

    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    with pytest.raises(HTTPException) as resend_error:
        await resend_verification(
            ResendVerificationRequest(email="user@example.com"),
            _FakeSession(),
            ResendEmailService(),
            _FakeRateLimiter(),
        )
    assert resend_error.value.status_code == 503

    registration_session = _FakeSession()
    with pytest.raises(HTTPException) as registration_error:
        await register(
            RegisterRequest(
                username="test_user",
                email="user@example.com",
                password="SecurePass123!",
            ),
            _request(),
            registration_session,
            ResendEmailService(),
            _FakeRateLimiter(),
        )
    assert registration_error.value.status_code == 503
    assert registration_session.database.users == []


@pytest.mark.asyncio
async def test_registration_rate_limit_configuration_failure_fails_closed():
    def forbidden_session_factory():
        raise AssertionError("Database must not be accessed without the HMAC secret.")

    limiter = PersistentRateLimiter(
        session_factory=forbidden_session_factory,
        secret_provider=lambda: None,
    )
    with pytest.raises(HTTPException) as error:
        await register(
            RegisterRequest(
                username="test_user",
                email="user@example.com",
                password="SecurePass123!",
            ),
            _request(),
            _FakeSession(),
            MockEmailService(),
            limiter,
        )
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_email_delivery_failure_does_not_claim_registration_succeeded(monkeypatch):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr(
        "backend.app.services.registration.hash_password",
        lambda password: "$argon2id$test-hash",
    )

    class FailingEmailService(MockEmailService):
        async def send_verification_email(self, to_email, username, code):
            raise EmailDeliveryError("delivery unavailable")

    session = _FakeSession()
    with pytest.raises(HTTPException) as error:
        await register(
            RegisterRequest(
                username="test_user",
                email="user@example.com",
                password="SecurePass123!",
            ),
            _request(),
            session,
            FailingEmailService(),
            _FakeRateLimiter(),
        )

    assert error.value.status_code == 503
    assert "account was created" in error.value.detail
    assert len(session.database.users) == 1
    assert len(session.database.codes) == 1


@pytest.mark.asyncio
async def test_resend_delivery_failure_has_neutral_unconfirmed_response(monkeypatch, caplog):
    monkeypatch.setenv("OTP_HMAC_SECRET", OTP_SECRET)
    monkeypatch.setattr("backend.app.services.registration._utc_now", lambda: NOW)
    user = _user()
    old_code = _code(user, "123456")

    class FailingEmailService(MockEmailService):
        async def send_verification_email(self, to_email, username, code):
            raise EmailDeliveryError("delivery unavailable")

    response = await resend_verification(
        ResendVerificationRequest(email=user.email),
        _FakeSession(scalar_values=[user], scalar_rows=[[old_code]]),
        FailingEmailService(),
        _FakeRateLimiter(),
    )

    assert "does not confirm delivery" in response.message
    assert "delivery failed" in caplog.text

"""Persistent, concurrency-safe rate limiting for authentication requests."""

import hashlib
import hmac
import ipaddress
import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import ConfigurationError, settings
from backend.app.models import AuthRateLimitEvent

REGISTRATION_SCOPE = "registration"
DEMO_CREATION_SCOPE = "demo_creation"
VERIFICATION_EMAIL_SCOPE = "verification_email"
LOGIN_IP_SCOPE = "login_ip"
LOGIN_IDENTIFIER_SCOPE = "login_identifier"
PASSWORD_RESET_REQUEST_EMAIL_SCOPE = "password_reset_request_email"
PASSWORD_RESET_REQUEST_IP_SCOPE = "password_reset_request_ip"
PASSWORD_RESET_SUBMIT_EMAIL_SCOPE = "password_reset_submit_email"
PASSWORD_RESET_SUBMIT_IP_SCOPE = "password_reset_submit_ip"
MAX_RATE_LIMIT_WINDOW = timedelta(days=1)

REGISTRATION_LIMIT = 10
REGISTRATION_WINDOW = timedelta(hours=1)
DEMO_CREATION_LIMIT = 10
DEMO_CREATION_WINDOW = timedelta(hours=1)
VERIFICATION_EMAIL_LIMIT = 5
VERIFICATION_EMAIL_WINDOW = timedelta(days=1)
VERIFICATION_EMAIL_COOLDOWN = timedelta(seconds=60)
LOGIN_IP_LIMIT = 10
LOGIN_IP_WINDOW = timedelta(minutes=15)
LOGIN_IDENTIFIER_LIMIT = 10
LOGIN_IDENTIFIER_WINDOW = timedelta(hours=1)
PASSWORD_RESET_REQUEST_EMAIL_LIMIT = 5
PASSWORD_RESET_REQUEST_EMAIL_WINDOW = timedelta(days=1)
PASSWORD_RESET_REQUEST_EMAIL_COOLDOWN = timedelta(seconds=60)
PASSWORD_RESET_REQUEST_IP_LIMIT = 20
PASSWORD_RESET_REQUEST_IP_WINDOW = timedelta(hours=1)
PASSWORD_RESET_SUBMIT_EMAIL_LIMIT = 10
PASSWORD_RESET_SUBMIT_EMAIL_WINDOW = timedelta(hours=1)
PASSWORD_RESET_SUBMIT_IP_LIMIT = 30
PASSWORD_RESET_SUBMIT_IP_WINDOW = timedelta(hours=1)

_READ_COMMITTED_SQL = text("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
_ADVISORY_LOCK_SQL = text("SELECT pg_advisory_xact_lock(:lock_key)")
_DATABASE_CLOCK_SQL = text("SELECT clock_timestamp()")
_RATE_LIMIT_STATS_SQL = text("""
    SELECT COUNT(*), MIN(created_at), MAX(created_at)
    FROM auth_rate_limit_events
    WHERE scope = :scope
      AND subject_hash = :subject_hash
      AND created_at > :window_start
""")
_CLEANUP_SQL = text("""
    WITH expired AS (
        SELECT id
        FROM auth_rate_limit_events
        WHERE created_at < :cutoff
        ORDER BY created_at
        LIMIT :batch_size
        FOR UPDATE SKIP LOCKED
    )
    DELETE FROM auth_rate_limit_events AS event
    USING expired
    WHERE event.id = expired.id
    RETURNING event.id
""")


class RateLimitExceeded(RuntimeError):
    """Raised when a request would exceed its configured rolling limit."""

    def __init__(self, retry_after: timedelta) -> None:
        self.retry_after = max(retry_after, timedelta(seconds=1))
        self.retry_after_seconds = max(1, math.ceil(self.retry_after.total_seconds()))
        super().__init__("Too many requests. Please try again later.")


class RateLimitSubjectError(ValueError):
    """Raised when a request does not provide a valid rate-limit subject."""


@dataclass(frozen=True)
class RateLimitPolicy:
    max_requests: int
    window: timedelta
    cooldown: timedelta | None = None

    def __post_init__(self) -> None:
        if self.max_requests <= 0 or self.window <= timedelta(0):
            raise ValueError("Rate-limit count and window must be positive.")
        if self.cooldown is not None and (
            self.cooldown <= timedelta(0) or self.cooldown > self.window
        ):
            raise ValueError("Rate-limit cooldown must be positive and no longer than its window.")


LOGIN_IP_POLICY = RateLimitPolicy(LOGIN_IP_LIMIT, LOGIN_IP_WINDOW)
LOGIN_IDENTIFIER_POLICY = RateLimitPolicy(
    LOGIN_IDENTIFIER_LIMIT,
    LOGIN_IDENTIFIER_WINDOW,
)
DEMO_CREATION_POLICY = RateLimitPolicy(
    DEMO_CREATION_LIMIT,
    DEMO_CREATION_WINDOW,
)


class RequestClient(Protocol):
    host: str


class ClientAddressRequest(Protocol):
    client: RequestClient | None


class PersistentRateLimiter:
    """Check and record limits in one PostgreSQL transaction per request."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] | None = None,
        secret_provider: Callable[[], str] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._secret_provider = secret_provider or settings.get_auth_rate_limit_hmac_secret

    def _get_session_factory(self) -> Callable[[], AsyncSession]:
        if self._session_factory is None:
            from backend.app.core.database import async_session_factory

            self._session_factory = async_session_factory
        return self._session_factory

    def fingerprint(self, scope: str, subject: str) -> str:
        secret = self._secret_provider()
        if (
            not isinstance(secret, str)
            or secret != secret.strip()
            or len(secret) < 32
        ):
            raise ConfigurationError(
                "The dedicated authentication rate-limit HMAC secret is missing or invalid."
            )
        return fingerprint_subject(
            scope,
            subject,
            secret=secret,
        )

    async def check_and_record(
        self,
        scope: str,
        subject: str,
        policy: RateLimitPolicy,
    ) -> None:
        subject_hash = self.fingerprint(scope, subject)
        lock_key = advisory_lock_key(scope, subject_hash)
        session_factory = self._get_session_factory()

        async with session_factory() as session:
            async with session.begin():
                await session.execute(_READ_COMMITTED_SQL)
                await session.execute(_ADVISORY_LOCK_SQL, {"lock_key": lock_key})
                clock_result = await session.execute(_DATABASE_CLOCK_SQL)
                now = require_aware_utc(clock_result.scalar_one())
                window_start = rolling_window_start(now, policy.window)
                stats_result = await session.execute(
                    _RATE_LIMIT_STATS_SQL,
                    {
                        "scope": scope,
                        "subject_hash": subject_hash,
                        "window_start": window_start,
                    },
                )
                request_count, oldest_request, latest_request = stats_result.one()
                retry_delays = []

                if policy.cooldown is not None and latest_request is not None:
                    cooldown_remaining = latest_request + policy.cooldown - now
                    if cooldown_remaining > timedelta(0):
                        retry_delays.append(cooldown_remaining)

                if request_count >= policy.max_requests:
                    if oldest_request is None:
                        retry_delays.append(policy.window)
                    else:
                        window_remaining = oldest_request + policy.window - now
                        if window_remaining > timedelta(0):
                            retry_delays.append(window_remaining)

                if retry_delays:
                    raise RateLimitExceeded(max(retry_delays))

                session.add(
                    AuthRateLimitEvent(
                        scope=scope,
                        subject_hash=subject_hash,
                    )
                )
                await session.flush()

    async def cleanup_expired(
        self,
        *,
        retention: timedelta = MAX_RATE_LIMIT_WINDOW,
        batch_size: int = 1000,
    ) -> int:
        if retention <= timedelta(0):
            raise ValueError("Rate-limit retention must be positive.")
        if batch_size <= 0:
            raise ValueError("Cleanup batch size must be positive.")

        session_factory = self._get_session_factory()
        async with session_factory() as session:
            async with session.begin():
                clock_result = await session.execute(_DATABASE_CLOCK_SQL)
                now = require_aware_utc(clock_result.scalar_one())
                result = await session.execute(
                    _CLEANUP_SQL,
                    {
                        "cutoff": now - retention,
                        "batch_size": batch_size,
                    },
                )
                return len(result.fetchall())


def fingerprint_subject(scope: str, subject: str, *, secret: str | None = None) -> str:
    """Return a scope-separated HMAC without retaining the normalized subject."""
    normalized = normalize_subject(scope, subject)
    key = settings.get_auth_rate_limit_hmac_secret() if secret is None else secret
    if (
        not isinstance(key, str)
        or key != key.strip()
        or len(key) < 32
    ):
        raise ConfigurationError(
            "The dedicated authentication rate-limit HMAC secret is missing or invalid."
        )
    message = scope.encode("utf-8") + b"\0" + normalized.encode("utf-8")
    return hmac.new(key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def normalize_subject(scope: str, subject: str) -> str:
    """Normalize supported subjects before fingerprinting them."""
    if not isinstance(subject, str) or not subject.strip():
        raise RateLimitSubjectError("A rate-limit subject is required.")
    if scope in {REGISTRATION_SCOPE, DEMO_CREATION_SCOPE, LOGIN_IP_SCOPE}:
        try:
            address = ipaddress.ip_address(subject.strip())
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            return address.compressed
        except ValueError:
            raise RateLimitSubjectError("A valid client IP address is required.") from None
    if scope == VERIFICATION_EMAIL_SCOPE:
        normalized_email = subject.strip().casefold()
        if len(normalized_email) > 255:
            raise RateLimitSubjectError("The email rate-limit subject is invalid.")
        return normalized_email
    if scope in {
        PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
        PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
    }:
        normalized_email = subject.strip().casefold()
        if len(normalized_email) > 255:
            raise RateLimitSubjectError("The email rate-limit subject is invalid.")
        return normalized_email
    if scope in {
        PASSWORD_RESET_REQUEST_IP_SCOPE,
        PASSWORD_RESET_SUBMIT_IP_SCOPE,
    }:
        try:
            address = ipaddress.ip_address(subject.strip())
            if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
                address = address.ipv4_mapped
            return address.compressed
        except ValueError:
            raise RateLimitSubjectError("A valid client IP address is required.") from None
    if scope == LOGIN_IDENTIFIER_SCOPE:
        normalized_identifier = subject.strip().casefold()
        if len(normalized_identifier) > 255:
            raise RateLimitSubjectError("The login rate-limit subject is invalid.")
        return normalized_identifier
    raise RateLimitSubjectError("Unsupported authentication rate-limit scope.")


def direct_client_ip(request: ClientAddressRequest) -> str:
    """Read the socket peer only; forwarded headers are intentionally ignored."""
    client = request.client
    if client is None or not client.host:
        raise RateLimitSubjectError("The direct client address is unavailable.")
    return client.host


def rolling_window_start(now: datetime, window: timedelta) -> datetime:
    """Calculate an aware UTC rolling-window cutoff."""
    now_utc = require_aware_utc(now)
    if window <= timedelta(0):
        raise ValueError("Rate-limit window must be positive.")
    return now_utc - window


def require_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Rate-limit timestamps must be timezone-aware.")
    return value.astimezone(timezone.utc)


def advisory_lock_key(scope: str, subject_hash: str) -> int:
    """Map a pseudonymous subject to a stable signed PostgreSQL advisory key."""
    digest = hashlib.sha256(
        scope.encode("utf-8") + b"\0" + subject_hash.encode("ascii")
    ).digest()
    return int.from_bytes(digest[:8], byteorder="big", signed=True)


rate_limiter = PersistentRateLimiter()


async def enforce_registration_limit(request: ClientAddressRequest) -> None:
    await rate_limiter.check_and_record(
        REGISTRATION_SCOPE,
        direct_client_ip(request),
        RateLimitPolicy(REGISTRATION_LIMIT, REGISTRATION_WINDOW),
    )


async def enforce_verification_email_limit(email: str) -> None:
    await rate_limiter.check_and_record(
        VERIFICATION_EMAIL_SCOPE,
        email,
        RateLimitPolicy(
            VERIFICATION_EMAIL_LIMIT,
            VERIFICATION_EMAIL_WINDOW,
            VERIFICATION_EMAIL_COOLDOWN,
        ),
    )

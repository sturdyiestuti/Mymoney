"""Forgot-password and password-reset workflows."""

import asyncio
import hmac
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import (
    generate_reset_token,
    hash_password,
    hash_reset_token,
)
from backend.app.models import PasswordResetToken, User
from backend.app.services.email import (
    BaseEmailService,
    EmailConfigurationError,
    EmailDeliveryError,
    ResendEmailService,
)
from backend.app.services.rate_limit import (
    PASSWORD_RESET_REQUEST_EMAIL_COOLDOWN,
    PASSWORD_RESET_REQUEST_EMAIL_LIMIT,
    PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
    PASSWORD_RESET_REQUEST_EMAIL_WINDOW,
    PASSWORD_RESET_REQUEST_IP_LIMIT,
    PASSWORD_RESET_REQUEST_IP_SCOPE,
    PASSWORD_RESET_REQUEST_IP_WINDOW,
    PASSWORD_RESET_SUBMIT_EMAIL_LIMIT,
    PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
    PASSWORD_RESET_SUBMIT_EMAIL_WINDOW,
    PASSWORD_RESET_SUBMIT_IP_LIMIT,
    PASSWORD_RESET_SUBMIT_IP_SCOPE,
    PASSWORD_RESET_SUBMIT_IP_WINDOW,
    ClientAddressRequest,
    PersistentRateLimiter,
    RateLimitPolicy,
    direct_client_ip,
)
from backend.app.services.sessions import revoke_user_sessions

logger = logging.getLogger(__name__)
PASSWORD_RESET_TOKEN_TTL = timedelta(minutes=15)
PASSWORD_RESET_MAX_ATTEMPTS = 3


class InvalidPasswordResetError(RuntimeError):
    """Raised when a password-reset token is invalid, expired, or exhausted."""


@dataclass(frozen=True)
class PasswordResetDelivery:
    """In-memory email payload; the raw code is never persisted or returned."""

    email: str
    username: str
    reset_code: str = field(repr=False)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _assert_email_service_configured(email_service: BaseEmailService) -> None:
    if isinstance(email_service, ResendEmailService) and not email_service.is_configured:
        raise EmailConfigurationError(
            "Email delivery service is not configured (missing RESEND_API_KEY)."
        )


async def _limit_reset_request(
    email: str,
    request: ClientAddressRequest,
    rate_limiter: PersistentRateLimiter,
) -> None:
    await rate_limiter.check_and_record(
        PASSWORD_RESET_REQUEST_IP_SCOPE,
        direct_client_ip(request),
        RateLimitPolicy(
            PASSWORD_RESET_REQUEST_IP_LIMIT,
            PASSWORD_RESET_REQUEST_IP_WINDOW,
        ),
    )
    await rate_limiter.check_and_record(
        PASSWORD_RESET_REQUEST_EMAIL_SCOPE,
        email,
        RateLimitPolicy(
            PASSWORD_RESET_REQUEST_EMAIL_LIMIT,
            PASSWORD_RESET_REQUEST_EMAIL_WINDOW,
            PASSWORD_RESET_REQUEST_EMAIL_COOLDOWN,
        ),
    )


async def _limit_reset_attempt(
    email: str,
    request: ClientAddressRequest,
    rate_limiter: PersistentRateLimiter,
) -> None:
    await rate_limiter.check_and_record(
        PASSWORD_RESET_SUBMIT_IP_SCOPE,
        direct_client_ip(request),
        RateLimitPolicy(
            PASSWORD_RESET_SUBMIT_IP_LIMIT,
            PASSWORD_RESET_SUBMIT_IP_WINDOW,
        ),
    )
    await rate_limiter.check_and_record(
        PASSWORD_RESET_SUBMIT_EMAIL_SCOPE,
        email,
        RateLimitPolicy(
            PASSWORD_RESET_SUBMIT_EMAIL_LIMIT,
            PASSWORD_RESET_SUBMIT_EMAIL_WINDOW,
        ),
    )


async def request_password_reset(
    email: str,
    request: ClientAddressRequest,
    session: AsyncSession,
    email_service: BaseEmailService,
    rate_limiter: PersistentRateLimiter,
) -> PasswordResetDelivery | None:
    """Create and send a reset token without disclosing account existence."""
    _assert_email_service_configured(email_service)
    await _limit_reset_request(email, request, rate_limiter)

    now = _utc_now()
    raw_token: str | None = None
    target_email: str | None = None
    target_username: str | None = None

    async with session.begin():
        user = await session.scalar(
            select(User)
            .where(func.lower(User.email) == email.lower())
            .with_for_update()
        )
        if user is not None and user.is_active and user.is_verified and not user.is_demo:
            active_tokens = await session.scalars(
                select(PasswordResetToken)
                .where(
                    PasswordResetToken.user_id == user.id,
                    PasswordResetToken.used_at.is_(None),
                )
                .with_for_update()
            )
            for active_token in active_tokens:
                active_token.used_at = now

            raw_token = generate_reset_token()
            session.add(
                PasswordResetToken(
                    user_id=user.id,
                    token_hash=hash_reset_token(raw_token),
                    attempts_left=PASSWORD_RESET_MAX_ATTEMPTS,
                    expires_at=now + PASSWORD_RESET_TOKEN_TTL,
                )
            )
            await session.flush()
            target_email = user.email
            target_username = user.username

    if (
        raw_token is None
        or target_email is None
        or target_username is None
    ):
        return None

    return PasswordResetDelivery(
        email=target_email,
        username=target_username,
        reset_code=raw_token,
    )


async def deliver_password_reset_email(
    email_service: BaseEmailService,
    delivery: PasswordResetDelivery,
) -> None:
    """Deliver after the generic response has been sent to reduce timing leaks."""
    try:
        await email_service.send_password_reset_email(
            delivery.email,
            delivery.username,
            delivery.reset_code,
        )
    except EmailDeliveryError:
        logger.error("Password-reset email delivery failed; delivery is unconfirmed.")


async def reset_password(
    email: str,
    reset_code: str,
    new_password: str,
    request: ClientAddressRequest,
    session: AsyncSession,
    rate_limiter: PersistentRateLimiter,
) -> None:
    """Consume one valid token, update the password, and revoke all sessions."""
    await _limit_reset_attempt(email, request, rate_limiter)
    now = _utc_now()
    invalid_token = False

    async with session.begin():
        user = await session.scalar(
            select(User)
            .where(func.lower(User.email) == email.lower())
            .with_for_update()
        )
        if user is None or not user.is_active or not user.is_verified or user.is_demo:
            invalid_token = True
        else:
            token = await session.scalar(
                select(PasswordResetToken)
                .where(
                    PasswordResetToken.user_id == user.id,
                    PasswordResetToken.used_at.is_(None),
                )
                .order_by(PasswordResetToken.created_at.desc())
                .limit(1)
                .with_for_update()
            )
            if token is None:
                invalid_token = True
            elif token.expires_at <= now or token.attempts_left <= 0:
                token.used_at = now
                invalid_token = True
            elif not hmac.compare_digest(hash_reset_token(reset_code), token.token_hash):
                token.attempts_left -= 1
                if token.attempts_left == 0:
                    token.used_at = now
                invalid_token = True
            else:
                user.hashed_password = await asyncio.to_thread(
                    hash_password,
                    new_password,
                )
                token.used_at = now
                await revoke_user_sessions(user.id, session, now=now)

    if invalid_token:
        raise InvalidPasswordResetError("The reset code is invalid or expired.")

"""Account registration and email-verification workflows."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.config import ConfigurationError, settings
from backend.app.core.security import (
    compute_otp_hmac,
    generate_otp_code,
    hash_password,
    verify_otp_hmac,
)
from backend.app.models import EmailVerificationCode, User
from backend.app.schemas.auth import RegisterRequest, RegisterResponse
from backend.app.services.email import (
    BaseEmailService,
    EmailConfigurationError,
    EmailDeliveryError,
    ResendEmailService,
)
from backend.app.services.rate_limit import (
    REGISTRATION_LIMIT,
    REGISTRATION_SCOPE,
    REGISTRATION_WINDOW,
    VERIFICATION_EMAIL_COOLDOWN,
    VERIFICATION_EMAIL_LIMIT,
    VERIFICATION_EMAIL_SCOPE,
    VERIFICATION_EMAIL_WINDOW,
    ClientAddressRequest,
    PersistentRateLimiter,
    RateLimitPolicy,
    direct_client_ip,
)
from backend.app.services.finance import create_default_people

logger = logging.getLogger(__name__)
VERIFICATION_CODE_TTL = timedelta(minutes=15)


class DuplicateAccountError(RuntimeError):
    """Raised when a case-insensitive username or email is already registered."""


class InvalidVerificationCodeError(RuntimeError):
    """Raised when a code is wrong, expired, exhausted, or already used."""


class RegistrationEmailDeliveryError(RuntimeError):
    """Raised when a new account was created but its email could not be sent."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _assert_email_service_configured(email_service: BaseEmailService) -> None:
    if isinstance(email_service, ResendEmailService) and not email_service.is_configured:
        raise EmailConfigurationError(
            "Email delivery service is not configured (missing RESEND_API_KEY)."
        )


def _is_unique_violation(error: IntegrityError) -> bool:
    sqlstate = getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", None
    )
    return sqlstate == "23505"


def _check_otp_configuration() -> None:
    settings.get_otp_hmac_secret()


async def register_account(
    payload: RegisterRequest,
    request: ClientAddressRequest,
    session: AsyncSession,
    email_service: BaseEmailService,
    rate_limiter: PersistentRateLimiter,
) -> RegisterResponse:
    """Create an unverified account and deliver its verification code."""
    await rate_limiter.check_and_record(
        REGISTRATION_SCOPE,
        direct_client_ip(request),
        RateLimitPolicy(REGISTRATION_LIMIT, REGISTRATION_WINDOW),
    )
    _check_otp_configuration()
    _assert_email_service_configured(email_service)

    hashed_password = await asyncio.to_thread(hash_password, payload.password)
    code = generate_otp_code()
    now = _utc_now()

    try:
        async with session.begin():
            user = User(
                username=payload.username,
                email=payload.email,
                hashed_password=hashed_password,
                is_verified=False,
                is_active=True,
                is_demo=False,
            )
            session.add(user)
            await session.flush()
            create_default_people(session, user.id)

            verification = EmailVerificationCode(
                user_id=user.id,
                code_hmac=compute_otp_hmac(str(user.id), code),
                attempts_left=5,
                expires_at=now + VERIFICATION_CODE_TTL,
            )
            session.add(verification)
            await session.flush()
            user_id = user.id
            username = user.username
            email = user.email
    except IntegrityError as error:
        if _is_unique_violation(error):
            raise DuplicateAccountError(
                "The username or email address cannot be registered."
            ) from error
        raise

    try:
        await email_service.send_verification_email(email, username, code)
    except EmailDeliveryError as error:
        raise RegistrationEmailDeliveryError(
            "The account was created, but its verification email could not be sent."
        ) from error

    return RegisterResponse(
        user_id=user_id,
        username=username,
        email=email,
        is_verified=False,
    )


async def verify_account_email(
    email: str,
    code: str,
    session: AsyncSession,
) -> None:
    """Consume a valid code and mark its account verified exactly once."""
    _check_otp_configuration()
    now = _utc_now()

    async with session.begin():
        user = await session.scalar(
            select(User)
            .where(func.lower(User.email) == email.lower())
            .with_for_update()
        )
        if user is None or user.is_verified:
            raise InvalidVerificationCodeError(
                "The verification code is invalid or expired."
            )

        verification = await session.scalar(
            select(EmailVerificationCode)
            .where(
                EmailVerificationCode.user_id == user.id,
                EmailVerificationCode.used_at.is_(None),
            )
            .order_by(EmailVerificationCode.created_at.desc())
            .limit(1)
            .with_for_update()
        )
        if verification is None or verification.used_at is not None:
            raise InvalidVerificationCodeError(
                "The verification code is invalid or expired."
            )
        if verification.expires_at <= now or verification.attempts_left <= 0:
            raise InvalidVerificationCodeError(
                "The verification code is invalid or expired."
            )

        if not verify_otp_hmac(str(user.id), code, verification.code_hmac):
            verification.attempts_left -= 1
            if verification.attempts_left == 0:
                verification.used_at = now
            invalid_code = True
        else:
            verification.used_at = now
            user.is_verified = True
            invalid_code = False

    if invalid_code:
        raise InvalidVerificationCodeError(
            "The verification code is invalid or expired."
        )


async def resend_verification_email(
    email: str,
    session: AsyncSession,
    email_service: BaseEmailService,
    rate_limiter: PersistentRateLimiter,
) -> None:
    """Request a code resend without disclosing whether an account exists."""
    await rate_limiter.check_and_record(
        VERIFICATION_EMAIL_SCOPE,
        email,
        RateLimitPolicy(
            VERIFICATION_EMAIL_LIMIT,
            VERIFICATION_EMAIL_WINDOW,
            VERIFICATION_EMAIL_COOLDOWN,
        ),
    )
    _check_otp_configuration()
    _assert_email_service_configured(email_service)

    code_to_send: str | None = None
    target_email: str | None = None
    target_username: str | None = None
    now = _utc_now()

    async with session.begin():
        user = await session.scalar(
            select(User)
            .where(func.lower(User.email) == email.lower())
            .with_for_update()
        )
        if user is not None and not user.is_verified:
            active_codes = await session.scalars(
                select(EmailVerificationCode)
                .where(
                    EmailVerificationCode.user_id == user.id,
                    EmailVerificationCode.used_at.is_(None),
                )
                .with_for_update()
            )
            for active_code in active_codes:
                active_code.used_at = now

            code_to_send = generate_otp_code()
            session.add(
                EmailVerificationCode(
                    user_id=user.id,
                    code_hmac=compute_otp_hmac(str(user.id), code_to_send),
                    attempts_left=5,
                    expires_at=now + VERIFICATION_CODE_TTL,
                )
            )
            await session.flush()
            target_email = user.email
            target_username = user.username

    if code_to_send is not None and target_email is not None and target_username is not None:
        try:
            await email_service.send_verification_email(
                target_email,
                target_username,
                code_to_send,
            )
        except EmailDeliveryError:
            logger.error("Verification email delivery failed; delivery is unconfirmed.")

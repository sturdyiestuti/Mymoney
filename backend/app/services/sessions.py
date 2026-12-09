"""Login and server-side session lifecycle operations."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import (
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    verify_password,
)
from backend.app.models import User, UserSession
from backend.app.schemas.auth import LoginRequest, UserSafeDetails
from backend.app.services.rate_limit import (
    LOGIN_IDENTIFIER_POLICY,
    LOGIN_IDENTIFIER_SCOPE,
    LOGIN_IP_POLICY,
    LOGIN_IP_SCOPE,
    ClientAddressRequest,
    PersistentRateLimiter,
    direct_client_ip,
)

SESSION_COOKIE_NAME = "mymoney_session"
CSRF_COOKIE_NAME = "mymoney_csrf"
SESSION_IDLE_TTL = timedelta(days=14)
SESSION_ABSOLUTE_TTL = timedelta(days=30)
CSRF_PREAUTH_TTL = timedelta(hours=1)


class LoginRejectedError(RuntimeError):
    """Raised for every invalid, unverified, or disabled login attempt."""


class SessionAuthenticationError(RuntimeError):
    """Raised when a server-side session is absent, invalid, or expired."""


@dataclass(frozen=True)
class IssuedSession:
    user: UserSafeDetails
    session_token: str
    csrf_token: str
    idle_expires_at: datetime
    absolute_expires_at: datetime


@dataclass(frozen=True)
class ValidatedSession:
    user: UserSafeDetails
    session_token: str
    idle_expires_at: datetime


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


async def login_user(
    payload: LoginRequest,
    request: ClientAddressRequest,
    session: AsyncSession,
    rate_limiter: PersistentRateLimiter,
) -> IssuedSession:
    """Authenticate credentials and create or rotate a hashed-token session."""
    identifier = payload.username_or_email.casefold()
    client_ip = direct_client_ip(request)
    await rate_limiter.check_and_record(LOGIN_IP_SCOPE, client_ip, LOGIN_IP_POLICY)
    await rate_limiter.check_and_record(
        LOGIN_IDENTIFIER_SCOPE,
        identifier,
        LOGIN_IDENTIFIER_POLICY,
    )

    if "@" in identifier:
        identity_filter = func.lower(User.email) == identifier
    else:
        identity_filter = func.lower(User.username) == identifier

    result = await session.execute(
        select(
            User.id,
            User.username,
            User.email,
            User.hashed_password,
            User.is_verified,
            User.is_active,
            User.is_demo,
        ).where(identity_filter)
    )
    account = result.one_or_none()
    await session.rollback()

    if account is None:
        await asyncio.to_thread(hash_password, payload.password)
        raise LoginRejectedError("Invalid username/email or password.")

    user_id, username, email, password_hash, is_verified, is_active, is_demo = account
    password_matches = await asyncio.to_thread(
        verify_password,
        payload.password,
        password_hash,
    )
    if not password_matches or not is_verified or not is_active or is_demo:
        raise LoginRejectedError("Invalid username/email or password.")

    now = _utc_now()
    session_token = generate_session_token()
    session_token_hash = hash_session_token(session_token)
    csrf_token = generate_csrf_token(session_token)
    old_session_token = getattr(request, "cookies", {}).get(SESSION_COOKIE_NAME)
    absolute_expires_at = now + SESSION_ABSOLUTE_TTL
    idle_expires_at = now + SESSION_IDLE_TTL

    async with session.begin():
        locked_user = await session.scalar(
            select(User).where(User.id == user_id).with_for_update()
        )
        if (
            locked_user is None
            or locked_user.hashed_password != password_hash
            or not locked_user.is_verified
            or not locked_user.is_active
            or locked_user.is_demo
        ):
            raise LoginRejectedError("Invalid username/email or password.")

        old_session = None
        if old_session_token:
            old_session = await session.scalar(
                select(UserSession)
                .where(
                    UserSession.session_token_hash
                    == hash_session_token(old_session_token)
                )
                .with_for_update()
            )

        if old_session is not None:
            old_session_is_valid = (
                old_session.revoked_at is None
                and old_session.idle_expires_at > now
                and old_session.absolute_expires_at > now
            )
            if old_session_is_valid and old_session.user_id == user_id:
                old_session.session_token_hash = session_token_hash
                old_session.last_active_at = now
                absolute_expires_at = old_session.absolute_expires_at
                idle_expires_at = min(now + SESSION_IDLE_TTL, absolute_expires_at)
                old_session.idle_expires_at = idle_expires_at
            else:
                if old_session.revoked_at is None:
                    old_session.revoked_at = now
                session.add(
                    UserSession(
                        user_id=user_id,
                        session_token_hash=session_token_hash,
                        last_active_at=now,
                        idle_expires_at=idle_expires_at,
                        absolute_expires_at=absolute_expires_at,
                    )
                )
        else:
            session.add(
                UserSession(
                    user_id=user_id,
                    session_token_hash=session_token_hash,
                    last_active_at=now,
                    idle_expires_at=idle_expires_at,
                    absolute_expires_at=absolute_expires_at,
                )
            )
        await session.flush()

    return IssuedSession(
        user=UserSafeDetails(
            user_id=user_id,
            username=username,
            email=email,
            is_verified=is_verified,
        ),
        session_token=session_token,
        csrf_token=csrf_token,
        idle_expires_at=idle_expires_at,
        absolute_expires_at=absolute_expires_at,
    )


async def validate_session(
    session_token: str,
    session: AsyncSession,
) -> ValidatedSession:
    """Validate a session, update activity, and slide its idle expiry safely."""
    now = _utc_now()
    validated: ValidatedSession | None = None

    async with session.begin():
        stored_session = await session.scalar(
            select(UserSession)
            .where(
                UserSession.session_token_hash == hash_session_token(session_token)
            )
            .with_for_update()
        )

        if stored_session is not None and stored_session.revoked_at is None:
            if (
                stored_session.idle_expires_at <= now
                or stored_session.absolute_expires_at <= now
            ):
                stored_session.revoked_at = now
            else:
                user = await session.scalar(
                    select(User).where(User.id == stored_session.user_id).with_for_update()
                )
                if (
                    user is None
                    or not user.is_active
                    or not user.is_verified
                    or user.is_demo
                ):
                    stored_session.revoked_at = now
                else:
                    stored_session.last_active_at = now
                    stored_session.idle_expires_at = min(
                        now + SESSION_IDLE_TTL,
                        stored_session.absolute_expires_at,
                    )
                    validated = ValidatedSession(
                        user=UserSafeDetails(
                            user_id=user.id,
                            username=user.username,
                            email=user.email,
                            is_verified=user.is_verified,
                        ),
                        session_token=session_token,
                        idle_expires_at=stored_session.idle_expires_at,
                    )

    if validated is None:
        raise SessionAuthenticationError("The session is invalid or expired.")
    return validated


async def revoke_current_session(
    session_token: str,
    session: AsyncSession,
) -> None:
    """Idempotently revoke the session represented by a presented token."""
    now = _utc_now()
    async with session.begin():
        stored_session = await session.scalar(
            select(UserSession)
            .where(
                UserSession.session_token_hash == hash_session_token(session_token)
            )
            .with_for_update()
        )
        if stored_session is not None and stored_session.revoked_at is None:
            stored_session.revoked_at = now


async def revoke_user_sessions(
    user_id: UUID,
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> None:
    """Revoke all active sessions; call inside password-change transactions."""
    revoked_at = now or _utc_now()
    active_sessions = await session.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
        .with_for_update()
    )
    for active_session in active_sessions:
        active_session.revoked_at = revoked_at

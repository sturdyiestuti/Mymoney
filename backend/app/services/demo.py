"""Isolated demo-account lifecycle and fictional sample data."""

import secrets
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.core.security import generate_session_token, hash_password, hash_session_token
from backend.app.models import (
    Budget,
    DemoWorkspace,
    JournalEntry,
    Loan,
    LoanRepayment,
    PeopleLedgerEntry,
    Person,
    Received,
    SavingsEntry,
    Spending,
    User,
    UserPreference,
)
from backend.app.schemas.auth import UserSafeDetails
from backend.app.services.finance import create_default_people

DEMO_COOKIE_NAME = "mymoney_demo_session"
DEMO_IDLE_TTL = timedelta(hours=24)
_DEMO_PASSWORD_HASH = hash_password(secrets.token_urlsafe(32))


class DemoSessionAuthenticationError(RuntimeError):
    """Raised when a demo token is missing, invalid, expired, or revoked."""


@dataclass(frozen=True)
class CreatedDemoSession:
    user_id: UUID
    username: str
    session_token: str
    expires_at: datetime


@dataclass(frozen=True)
class ValidatedDemoSession:
    user: UserSafeDetails
    session_token: str
    expires_at: datetime


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_user(user: User) -> UserSafeDetails:
    return UserSafeDetails(
        user_id=user.id,
        username="Demo workspace",
        email="demo@invalid.example",
        is_verified=True,
        is_demo=True,
    )


async def _seed_demo_data(session: AsyncSession, user: User) -> None:
    today = _utc_now().date()
    create_default_people(session, user.id)
    await session.flush()
    session.add_all(
        [
            Spending(
                user_id=user.id,
                amount=840,
                date=today - timedelta(days=2),
                category="Home",
                description="Fictional household purchase",
            ),
            Spending(
                user_id=user.id,
                amount=420,
                date=today - timedelta(days=1),
                category="Transport",
                description="Fictional local trip",
            ),
            Spending(
                user_id=user.id,
                amount=1250,
                date=today,
                category="Date",
                description="Fictional cafe visit",
            ),
            Received(
                user_id=user.id,
                amount=3000,
                date=today - timedelta(days=3),
                description="Fictional sample receipt",
            ),
        ]
    )
    budget = Budget(
        user_id=user.id,
        name="Sample monthly budget",
        limit_amount=18000,
        start_date=today - timedelta(days=15),
        end_date=today + timedelta(days=15),
    )
    session.add(budget)
    session.add(
        SavingsEntry(
            user_id=user.id,
            kind="deposit",
            amount=5000,
            date=today - timedelta(days=4),
            description="Fictional sample savings",
        )
    )
    loan = Loan(
        user_id=user.id,
        kind="borrowed",
        lender="Sample lender",
        amount=4000,
        date=today - timedelta(days=8),
        description="Fictional sample loan",
    )
    session.add(loan)
    await session.flush()
    session.add(
        LoanRepayment(
            user_id=user.id,
            loan_id=loan.id,
            amount=1000,
            date=today - timedelta(days=2),
            description="Fictional sample repayment",
        )
    )
    session.add(
        JournalEntry(
            user_id=user.id,
            entry_date=today - timedelta(days=1),
            primary_mood="Peaceful",
            feelings=["Happy"],
            journal_text="A fictional example journal entry.",
            skipped=False,
        )
    )
    session.add(UserPreference(user_id=user.id))


async def create_demo_workspace(session: AsyncSession) -> CreatedDemoSession:
    now = _utc_now()
    session_token = generate_session_token()
    user_suffix = uuid4().hex
    user = User(
        id=uuid4(),
        username=f"demo_{user_suffix}",
        email=f"demo-{user_suffix}@demo.invalid",
        hashed_password=_DEMO_PASSWORD_HASH,
        timezone="UTC",
        is_verified=True,
        is_active=True,
        is_demo=True,
    )
    async with session.begin():
        session.add(user)
        await session.flush()
        await _seed_demo_data(session, user)
        session.add(
            DemoWorkspace(
                user_id=user.id,
                token_hash=hash_session_token(session_token),
                last_active_at=now,
                expires_at=now + DEMO_IDLE_TTL,
            )
        )
        await session.flush()
    return CreatedDemoSession(
        user_id=user.id,
        username="Demo workspace",
        session_token=session_token,
        expires_at=now + DEMO_IDLE_TTL,
    )


async def validate_demo_session(
    session_token: str,
    session: AsyncSession,
) -> ValidatedDemoSession:
    now = _utc_now()
    validated: ValidatedDemoSession | None = None
    async with session.begin():
        workspace = await session.scalar(
            select(DemoWorkspace)
            .where(DemoWorkspace.token_hash == hash_session_token(session_token))
            .with_for_update()
        )
        if workspace is not None:
            user = await session.scalar(
                select(User).where(User.id == workspace.user_id).with_for_update()
            )
            if (
                workspace.expires_at <= now
                or user is None
                or not user.is_demo
                or not user.is_active
            ):
                if user is not None and user.is_demo:
                    await session.delete(user)
            else:
                workspace.last_active_at = now
                workspace.expires_at = now + DEMO_IDLE_TTL
                validated = ValidatedDemoSession(
                    user=_safe_user(user),
                    session_token=session_token,
                    expires_at=workspace.expires_at,
                )
    if validated is None:
        raise DemoSessionAuthenticationError("The demo workspace is invalid or expired.")
    return validated


async def end_demo_session(
    session_token: str,
    session: AsyncSession,
) -> None:
    async with session.begin():
        workspace = await session.scalar(
            select(DemoWorkspace)
            .where(DemoWorkspace.token_hash == hash_session_token(session_token))
            .with_for_update()
        )
        if workspace is not None:
            user = await session.scalar(
                select(User).where(User.id == workspace.user_id).with_for_update()
            )
            if user is not None and user.is_demo:
                await session.delete(user)


async def reset_demo_workspace(
    user_id: UUID,
    session_token: str,
    session: AsyncSession,
) -> None:
    now = _utc_now()
    async with session.begin():
        workspace = await session.scalar(
            select(DemoWorkspace)
            .where(
                DemoWorkspace.user_id == user_id,
                DemoWorkspace.token_hash == hash_session_token(session_token),
                DemoWorkspace.expires_at > now,
            )
            .with_for_update()
        )
        user = await session.scalar(
            select(User).where(User.id == user_id).with_for_update()
        )
        if workspace is None or user is None or not user.is_demo:
            raise HTTPException(status_code=404, detail="Demo workspace not found.")

        await session.execute(delete(LoanRepayment).where(LoanRepayment.user_id == user_id))
        await session.execute(delete(Loan).where(Loan.user_id == user_id))
        await session.execute(delete(SavingsEntry).where(SavingsEntry.user_id == user_id))
        await session.execute(delete(Budget).where(Budget.user_id == user_id))
        await session.execute(delete(JournalEntry).where(JournalEntry.user_id == user_id))
        await session.execute(delete(Spending).where(Spending.user_id == user_id))
        await session.execute(delete(PeopleLedgerEntry).where(PeopleLedgerEntry.user_id == user_id))
        await session.execute(delete(Received).where(Received.user_id == user_id))
        await session.execute(delete(Person).where(Person.user_id == user_id))
        await _seed_demo_data(session, user)
        workspace.last_active_at = now
        workspace.expires_at = now + DEMO_IDLE_TTL


async def cleanup_expired_demo_workspaces(session: AsyncSession) -> int:
    now = _utc_now()
    async with session.begin():
        result = await session.execute(
            delete(User).where(
                User.is_demo.is_(True),
                ~exists(
                    select(DemoWorkspace.user_id).where(
                        DemoWorkspace.user_id == User.id,
                        DemoWorkspace.expires_at > now,
                    )
                ),
            )
        )
        return result.rowcount or 0

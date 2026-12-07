"""Tenant-scoped People, ledger, Spending, and Received operations."""

import uuid
from datetime import date, datetime, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import PeopleLedgerEntry, Person, Received, Spending, User
from backend.app.schemas.finance import (
    LedgerEntryResponse,
    PeopleLedgerResponse,
    PeopleListResponse,
    PersonSummary,
    ReceivedListResponse,
    ReceivedResponse,
    SpendingListResponse,
    SpendingResponse,
)

DEFAULT_PEOPLE = ("SP", "NP", "PP")


class DuplicatePersonError(RuntimeError):
    """Raised when a user attempts to create a duplicate person name."""


def create_default_people(session: AsyncSession, user_id: uuid.UUID) -> None:
    """Add the standard People records to the caller's account transaction."""
    for sort_order, name in enumerate(DEFAULT_PEOPLE):
        session.add(
            Person(
                user_id=user_id,
                name=name,
                sort_order=sort_order,
                is_archived=False,
            )
        )


def _is_unique_violation(error: IntegrityError) -> bool:
    sqlstate = getattr(error.orig, "sqlstate", None) or getattr(
        error.orig, "pgcode", None
    )
    return sqlstate == "23505"


async def list_people(
    user_id: uuid.UUID,
    session: AsyncSession,
) -> PeopleListResponse:
    rows = (
        await session.execute(
            select(
                Person,
                func.coalesce(func.sum(PeopleLedgerEntry.amount), 0).label("net"),
                func.count(PeopleLedgerEntry.id).label("entries"),
            )
            .outerjoin(
                PeopleLedgerEntry,
                and_(
                    PeopleLedgerEntry.user_id == Person.user_id,
                    PeopleLedgerEntry.person_id == Person.id,
                ),
            )
            .where(Person.user_id == user_id)
            .group_by(Person.id)
            .order_by(Person.sort_order, Person.id)
        )
    ).all()
    people = [
        PersonSummary(
            id=person.id,
            name=person.name,
            sort_order=person.sort_order,
            is_archived=person.is_archived,
            net=net,
            entries=entries,
        )
        for person, net, entries in rows
    ]
    return PeopleListResponse(
        people=[person for person in people if not person.is_archived],
        archived_people=[person for person in people if person.is_archived],
    )


async def _get_owned_person(
    user_id: UUID,
    person_id: int,
    session: AsyncSession,
    *,
    for_update: bool = False,
) -> Person:
    statement = select(Person).where(
        Person.id == person_id,
        Person.user_id == user_id,
    )
    if for_update:
        statement = statement.with_for_update()
    person = await session.scalar(statement)
    if person is None:
        raise HTTPException(status_code=404, detail="Person not found.")
    return person


async def _get_user_timezone(
    user_id: uuid.UUID,
    session: AsyncSession,
) -> str:
    user_timezone = await session.scalar(
        select(User.timezone).where(User.id == user_id)
    )
    if user_timezone is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return user_timezone


async def create_person(
    user_id: uuid.UUID,
    name: str,
    session: AsyncSession,
) -> PeopleListResponse:
    try:
        async with session.begin():
            next_order = await session.scalar(
                select(func.coalesce(func.max(Person.sort_order), -1) + 1).where(
                    Person.user_id == user_id
                )
            )
            session.add(
                Person(
                    user_id=user_id,
                    name=name,
                    sort_order=next_order,
                    is_archived=False,
                )
            )
    except IntegrityError as error:
        if _is_unique_violation(error):
            raise DuplicatePersonError("A person with that name already exists.") from error
        raise
    return await list_people(user_id, session)


async def update_person(
    user_id: uuid.UUID,
    person_id: int,
    name: str,
    session: AsyncSession,
) -> PeopleListResponse:
    try:
        async with session.begin():
            person = await _get_owned_person(
                user_id,
                person_id,
                session,
                for_update=True,
            )
            person.name = name
            user_timezone = await _get_user_timezone(user_id, session)
            entries = await session.scalars(
                select(PeopleLedgerEntry)
                .where(
                    PeopleLedgerEntry.user_id == user_id,
                    PeopleLedgerEntry.person_id == person_id,
                    PeopleLedgerEntry.amount < 0,
                )
                .with_for_update()
            )
            for entry in entries:
                await synchronize_people_spending(
                    session,
                    entry,
                    person,
                    user_timezone,
                )
    except IntegrityError as error:
        if _is_unique_violation(error):
            raise DuplicatePersonError("A person with that name already exists.") from error
        raise
    return await list_people(user_id, session)


async def set_person_archived(
    user_id: uuid.UUID,
    person_id: int,
    is_archived: bool,
    session: AsyncSession,
) -> PeopleListResponse:
    async with session.begin():
        person = await _get_owned_person(
            user_id,
            person_id,
            session,
            for_update=True,
        )
        person.is_archived = is_archived
    return await list_people(user_id, session)


async def get_people_ledger(
    user_id: uuid.UUID,
    person_id: int,
    session: AsyncSession,
) -> PeopleLedgerResponse:
    person = await _get_owned_person(user_id, person_id, session)
    entries = list(
        await session.scalars(
            select(PeopleLedgerEntry)
            .where(
                PeopleLedgerEntry.user_id == user_id,
                PeopleLedgerEntry.person_id == person_id,
            )
            .order_by(PeopleLedgerEntry.id.desc())
        )
    )
    return PeopleLedgerResponse(
        person=person.name,
        net=sum(entry.amount for entry in entries),
        entries=[
            LedgerEntryResponse(
                id=entry.id,
                person_id=entry.person_id,
                person=person.name,
                amount=entry.amount,
                description=entry.description,
                created_at=entry.created_at,
            )
            for entry in entries
        ],
    )


async def synchronize_people_spending(
    session: AsyncSession,
    entry: PeopleLedgerEntry,
    person: Person,
    user_timezone: str,
) -> None:
    linked = await session.scalar(
        select(Spending)
        .where(
            Spending.user_id == entry.user_id,
            Spending.source_entry_id == entry.id,
        )
        .with_for_update()
    )
    if entry.amount >= 0:
        if linked is not None:
            await session.delete(linked)
        return

    local_date = entry.created_at.astimezone(ZoneInfo(user_timezone)).date()
    description = entry.description.strip() or f"People payment: {person.name}"
    if linked is None:
        linked = Spending(
            user_id=entry.user_id,
            amount=abs(entry.amount),
            date=local_date,
            category="Others",
            description=description,
            source_entry_id=entry.id,
        )
        session.add(linked)
    else:
        linked.amount = abs(entry.amount)
        linked.date = local_date
        linked.category = "Others"
        linked.description = description
    await session.flush()


async def create_people_ledger_entry(
    user_id: uuid.UUID,
    person_id: int,
    amount: int,
    description: str,
    session: AsyncSession,
) -> PeopleLedgerResponse:
    async with session.begin():
        person = await _get_owned_person(
            user_id,
            person_id,
            session,
            for_update=True,
        )
        user_timezone = await _get_user_timezone(user_id, session)
        entry = PeopleLedgerEntry(
            user_id=user_id,
            person_id=person_id,
            amount=amount,
            description=description.strip(),
            created_at=datetime.now(timezone.utc),
        )
        session.add(entry)
        await session.flush()
        await synchronize_people_spending(
            session,
            entry,
            person,
            user_timezone,
        )
    return await get_people_ledger(user_id, person_id, session)


async def update_people_ledger_entry(
    user_id: uuid.UUID,
    person_id: int,
    entry_id: int,
    amount: int,
    description: str,
    session: AsyncSession,
) -> PeopleLedgerResponse:
    async with session.begin():
        person = await _get_owned_person(
            user_id,
            person_id,
            session,
            for_update=True,
        )
        entry = await session.scalar(
            select(PeopleLedgerEntry)
            .where(
                PeopleLedgerEntry.id == entry_id,
                PeopleLedgerEntry.user_id == user_id,
                PeopleLedgerEntry.person_id == person_id,
            )
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="People entry not found.")
        user_timezone = await _get_user_timezone(user_id, session)
        entry.amount = amount
        entry.description = description.strip()
        await synchronize_people_spending(
            session,
            entry,
            person,
            user_timezone,
        )
    return await get_people_ledger(user_id, person_id, session)


async def delete_people_ledger_entry(
    user_id: uuid.UUID,
    person_id: int,
    entry_id: int,
    session: AsyncSession,
) -> PeopleLedgerResponse:
    async with session.begin():
        await _get_owned_person(
            user_id,
            person_id,
            session,
            for_update=True,
        )
        entry = await session.scalar(
            select(PeopleLedgerEntry)
            .where(
                PeopleLedgerEntry.id == entry_id,
                PeopleLedgerEntry.user_id == user_id,
                PeopleLedgerEntry.person_id == person_id,
            )
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="People entry not found.")
        await session.delete(entry)
    return await get_people_ledger(user_id, person_id, session)


async def list_spending(
    user_id: uuid.UUID,
    session: AsyncSession,
    *,
    query: str = "",
    category: str = "",
) -> SpendingListResponse:
    statement = select(Spending).where(Spending.user_id == user_id)
    query = query.strip()
    category = category.strip()
    if category:
        statement = statement.where(Spending.category == category)
    if query:
        pattern = f"%{query}%"
        statement = statement.where(
            Spending.description.ilike(pattern)
            | Spending.category.ilike(pattern)
            | Spending.date.cast(str).ilike(pattern)
            | Spending.amount.cast(str).ilike(pattern)
        )
    entries = list(
        await session.scalars(
            statement.order_by(Spending.date.desc(), Spending.id.desc())
        )
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(Spending.amount), 0)).where(
            Spending.user_id == user_id
        )
    )
    response_entries = [
        SpendingResponse(
            id=entry.id,
            amount=entry.amount,
            date=entry.date,
            category=entry.category,
            description=entry.description,
            source_entry_id=entry.source_entry_id,
        )
        for entry in entries
    ]
    return SpendingListResponse(
        total=total or 0,
        shown_total=sum(entry.amount for entry in entries),
        filtered=bool(query or category),
        entries=response_entries,
    )


async def create_spending(
    user_id: UUID,
    amount: int,
    entry_date: date,
    category: str,
    description: str,
    session: AsyncSession,
) -> SpendingListResponse:
    async with session.begin():
        session.add(
            Spending(
                user_id=user_id,
                amount=amount,
                date=entry_date,
                category=category,
                description=description.strip(),
            )
        )
    return await list_spending(user_id, session)


async def update_spending(
    user_id: UUID,
    entry_id: int,
    amount: int,
    entry_date: date,
    category: str,
    description: str,
    session: AsyncSession,
) -> SpendingListResponse:
    async with session.begin():
        entry = await session.scalar(
            select(Spending)
            .where(Spending.id == entry_id, Spending.user_id == user_id)
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Spending entry not found.")
        if entry.source_entry_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Edit this People payment in its People ledger.",
            )
        entry.amount = amount
        entry.date = entry_date
        entry.category = category
        entry.description = description.strip()
    return await list_spending(user_id, session)


async def delete_spending(
    user_id: uuid.UUID,
    entry_id: int,
    session: AsyncSession,
) -> SpendingListResponse:
    async with session.begin():
        entry = await session.scalar(
            select(Spending)
            .where(Spending.id == entry_id, Spending.user_id == user_id)
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Spending entry not found.")
        if entry.source_entry_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Delete this People payment in its People ledger.",
            )
        await session.delete(entry)
    return await list_spending(user_id, session)


async def list_received(
    user_id: uuid.UUID,
    session: AsyncSession,
) -> ReceivedListResponse:
    entries = list(
        await session.scalars(
            select(Received)
            .where(Received.user_id == user_id)
            .order_by(Received.date.desc(), Received.id.desc())
        )
    )
    total = await session.scalar(
        select(func.coalesce(func.sum(Received.amount), 0)).where(
            Received.user_id == user_id
        )
    )
    return ReceivedListResponse(
        total=total or 0,
        entries=[
            ReceivedResponse(
                id=entry.id,
                amount=entry.amount,
                date=entry.date,
                description=entry.description,
            )
            for entry in entries
        ],
    )


async def create_received(
    user_id: UUID,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> ReceivedListResponse:
    async with session.begin():
        session.add(
            Received(
                user_id=user_id,
                amount=amount,
                date=entry_date,
                description=description.strip(),
            )
        )
    return await list_received(user_id, session)


async def update_received(
    user_id: UUID,
    entry_id: int,
    amount: int,
    entry_date: date,
    description: str,
    session: AsyncSession,
) -> ReceivedListResponse:
    async with session.begin():
        entry = await session.scalar(
            select(Received)
            .where(Received.id == entry_id, Received.user_id == user_id)
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Received entry not found.")
        entry.amount = amount
        entry.date = entry_date
        entry.description = description.strip()
    return await list_received(user_id, session)


async def delete_received(
    user_id: uuid.UUID,
    entry_id: int,
    session: AsyncSession,
) -> ReceivedListResponse:
    async with session.begin():
        entry = await session.scalar(
            select(Received)
            .where(Received.id == entry_id, Received.user_id == user_id)
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Received entry not found.")
        await session.delete(entry)
    return await list_received(user_id, session)

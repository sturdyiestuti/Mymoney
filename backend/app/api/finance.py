"""Authenticated tenant-scoped finance endpoints."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import get_current_user, require_csrf
from backend.app.core.database import get_db
from backend.app.schemas.auth import UserSafeDetails
from backend.app.schemas.finance import (
    LedgerEntryCreate,
    PeopleLedgerResponse,
    PeopleListResponse,
    PersonCreate,
    ReceivedInput,
    ReceivedListResponse,
    SpendingInput,
    SpendingListResponse,
)
from backend.app.services.finance import (
    DuplicatePersonError,
    create_people_ledger_entry,
    create_person,
    create_received,
    create_spending,
    delete_people_ledger_entry,
    delete_received,
    delete_spending,
    get_people_ledger,
    list_people,
    list_received,
    list_spending,
    set_person_archived,
    update_people_ledger_entry,
    update_person,
    update_received,
    update_spending,
)
from fastapi import HTTPException

router = APIRouter(tags=["financial records"])
PersonId = Annotated[int, Path(gt=0)]
EntryId = Annotated[int, Path(gt=0)]


@router.get("/api/people", response_model=PeopleListResponse)
async def read_people(
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> PeopleListResponse:
    return await list_people(current_user.user_id, session)


@router.post(
    "/api/people",
    response_model=PeopleListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_person(
    payload: PersonCreate,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleListResponse:
    try:
        return await create_person(current_user.user_id, payload.name, session)
    except DuplicatePersonError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error),
        ) from error


@router.put("/api/people/{person_id}", response_model=PeopleListResponse)
async def edit_person(
    person_id: PersonId,
    payload: PersonCreate,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleListResponse:
    try:
        return await update_person(
            current_user.user_id,
            person_id,
            payload.name,
            session,
        )
    except DuplicatePersonError as error:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(error),
        ) from error


@router.post(
    "/api/people/{person_id}/archive",
    response_model=PeopleListResponse,
)
async def archive_person(
    person_id: PersonId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleListResponse:
    return await set_person_archived(
        current_user.user_id,
        person_id,
        True,
        session,
    )


@router.post(
    "/api/people/{person_id}/restore",
    response_model=PeopleListResponse,
)
async def restore_person(
    person_id: PersonId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleListResponse:
    return await set_person_archived(
        current_user.user_id,
        person_id,
        False,
        session,
    )


@router.get(
    "/api/people/{person_id}/entries",
    response_model=PeopleLedgerResponse,
)
async def read_people_ledger(
    person_id: PersonId,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> PeopleLedgerResponse:
    return await get_people_ledger(current_user.user_id, person_id, session)


@router.post(
    "/api/people/{person_id}/entries",
    response_model=PeopleLedgerResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_people_ledger_entry(
    person_id: PersonId,
    payload: LedgerEntryCreate,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleLedgerResponse:
    return await create_people_ledger_entry(
        current_user.user_id,
        person_id,
        payload.amount,
        payload.description,
        session,
    )


@router.put(
    "/api/people/{person_id}/entries/{entry_id}",
    response_model=PeopleLedgerResponse,
)
async def edit_people_ledger_entry(
    person_id: PersonId,
    entry_id: EntryId,
    payload: LedgerEntryCreate,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleLedgerResponse:
    return await update_people_ledger_entry(
        current_user.user_id,
        person_id,
        entry_id,
        payload.amount,
        payload.description,
        session,
    )


@router.delete(
    "/api/people/{person_id}/entries/{entry_id}",
    response_model=PeopleLedgerResponse,
)
async def remove_people_ledger_entry(
    person_id: PersonId,
    entry_id: EntryId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> PeopleLedgerResponse:
    return await delete_people_ledger_entry(
        current_user.user_id,
        person_id,
        entry_id,
        session,
    )


@router.get("/api/spending", response_model=SpendingListResponse)
async def read_spending(
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    query: str = Query(default="", max_length=100),
    category: str = Query(default="", max_length=32),
) -> SpendingListResponse:
    return await list_spending(
        current_user.user_id,
        session,
        query=query,
        category=category,
    )


@router.post(
    "/api/spending",
    response_model=SpendingListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_spending(
    payload: SpendingInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SpendingListResponse:
    return await create_spending(
        current_user.user_id,
        payload.amount,
        payload.date,
        payload.category,
        payload.description,
        session,
    )


@router.put("/api/spending/{entry_id}", response_model=SpendingListResponse)
async def edit_spending(
    entry_id: EntryId,
    payload: SpendingInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SpendingListResponse:
    return await update_spending(
        current_user.user_id,
        entry_id,
        payload.amount,
        payload.date,
        payload.category,
        payload.description,
        session,
    )


@router.delete("/api/spending/{entry_id}", response_model=SpendingListResponse)
async def remove_spending(
    entry_id: EntryId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> SpendingListResponse:
    return await delete_spending(current_user.user_id, entry_id, session)


@router.get("/api/received", response_model=ReceivedListResponse)
async def read_received(
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> ReceivedListResponse:
    return await list_received(current_user.user_id, session)


@router.post(
    "/api/received",
    response_model=ReceivedListResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_received(
    payload: ReceivedInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> ReceivedListResponse:
    return await create_received(
        current_user.user_id,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.put("/api/received/{entry_id}", response_model=ReceivedListResponse)
async def edit_received(
    entry_id: EntryId,
    payload: ReceivedInput,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> ReceivedListResponse:
    return await update_received(
        current_user.user_id,
        entry_id,
        payload.amount,
        payload.date,
        payload.description,
        session,
    )


@router.delete("/api/received/{entry_id}", response_model=ReceivedListResponse)
async def remove_received(
    entry_id: EntryId,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> ReceivedListResponse:
    return await delete_received(current_user.user_id, entry_id, session)

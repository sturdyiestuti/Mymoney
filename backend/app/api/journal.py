"""Authenticated private journal and mood-history endpoints."""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.auth import get_current_user, require_csrf
from backend.app.core.database import get_db
from backend.app.schemas.auth import UserSafeDetails
from backend.app.schemas.journal import (
    JournalEntryInput,
    JournalEntryResponse,
    JournalResponse,
    MoodHistoryResponse,
)
from backend.app.services.journal import (
    create_journal_entry,
    delete_journal_entry,
    get_journal_entry,
    get_mood_history,
    list_journal,
    save_journal_entry,
    skip_journal_checkin,
)

router = APIRouter(tags=["private journal and mood"])
EntryDate = Annotated[date, Path()]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/api/journal/mood-history", response_model=MoodHistoryResponse)
async def read_mood_history(
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
    start: date | None = Query(default=None),
    end: date | None = Query(default=None),
) -> MoodHistoryResponse:
    if start is not None and end is not None and end < start:
        raise HTTPException(
            status_code=422,
            detail="End date must be on or after the start date.",
        )
    _no_store(response)
    return await get_mood_history(
        current_user.user_id,
        session,
        start=start,
        end=end,
    )


@router.get("/api/journal", response_model=JournalResponse)
async def read_journal(
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> JournalResponse:
    _no_store(response)
    return await list_journal(current_user.user_id, session)


@router.get(
    "/api/journal/{entry_date}",
    response_model=JournalEntryResponse,
)
async def read_journal_entry(
    entry_date: EntryDate,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    session: AsyncSession = Depends(get_db),
) -> JournalEntryResponse:
    _no_store(response)
    return await get_journal_entry(
        current_user.user_id,
        entry_date,
        session,
    )


@router.post(
    "/api/journal/{entry_date}",
    response_model=JournalResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_journal_entry(
    entry_date: EntryDate,
    payload: JournalEntryInput,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> JournalResponse:
    _no_store(response)
    return await create_journal_entry(
        current_user.user_id,
        entry_date,
        payload.primary_mood,
        payload.feelings,
        payload.journal_text,
        session,
    )


@router.put(
    "/api/journal/{entry_date}",
    response_model=JournalResponse,
)
async def edit_journal_entry(
    entry_date: EntryDate,
    payload: JournalEntryInput,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> JournalResponse:
    _no_store(response)
    return await save_journal_entry(
        current_user.user_id,
        entry_date,
        payload.primary_mood,
        payload.feelings,
        payload.journal_text,
        session,
    )


@router.post(
    "/api/journal/{entry_date}/skip",
    response_model=JournalResponse,
)
async def skip_journal_entry(
    entry_date: EntryDate,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> JournalResponse:
    _no_store(response)
    return await skip_journal_checkin(
        current_user.user_id,
        entry_date,
        session,
    )


@router.delete(
    "/api/journal/{entry_date}",
    response_model=JournalResponse,
)
async def remove_journal_entry(
    entry_date: EntryDate,
    response: Response,
    current_user: UserSafeDetails = Depends(get_current_user),
    _csrf: None = Depends(require_csrf),
    session: AsyncSession = Depends(get_db),
) -> JournalResponse:
    _no_store(response)
    return await delete_journal_entry(
        current_user.user_id,
        entry_date,
        session,
    )

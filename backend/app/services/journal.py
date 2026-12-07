"""Private journal persistence and local mood-history summaries."""

import re
from collections import Counter
from datetime import date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models import JournalEntry, User
from backend.app.models.journal import MOODS, MOOD_EMOJI
from backend.app.schemas.journal import (
    JournalEntryResponse,
    JournalResponse,
    JournalTheme,
    JournalThemeEvidence,
    JournalToday,
    MoodChoice,
    MoodHistoryEntry,
    MoodHistoryResponse,
    MoodTotal,
    RecurringMood,
    RecurringTheme,
)

JOURNAL_THEME_TERMS = {
    "Food & meals": (
        "breakfast", "brunch", "lunch", "dinner", "meal", "snack", "food",
        "ate", "eaten", "cooked", "restaurant", "cafe", "coffee", "tea",
    ),
    "Activities & events": (
        "walk", "walked", "run", "ran", "workout", "exercise", "worked out",
        "studied", "study", "read", "watched", "visited", "travelled",
        "traveled", "event", "meeting", "class", "concert", "party",
        "appointment", "trip", "hike", "swimming", "dancing", "celebration",
        "errands", "cleaned",
    ),
    "Social interactions": (
        "friend", "friends", "family", "talked", "spoke", "called", "met",
        "partner", "colleague", "coworker", "together",
    ),
    "Purchases mentioned": (
        "spent", "bought", "purchase", "purchased", "paid for", "shopping",
    ),
    "Positive experiences mentioned": (
        "happy", "amazing", "excited", "peaceful", "grateful", "enjoyed",
        "proud", "good day", "great day", "laughed", "celebrated",
        "thankful", "succeeded", "supportive",
    ),
    "Difficult experiences mentioned": (
        "sad", "angry", "frustrated", "anxious", "overwhelmed", "lonely",
        "tired", "worried", "stressful", "difficult", "hard day", "upset",
        "argument", "conflict", "disappointed", "nervous", "overloaded",
    ),
}
JOURNAL_MOOD_TERMS = MOODS + (
    "calm", "stressed", "nervous", "relieved", "hopeful", "disappointed",
    "content", "irritated", "joyful", "worried", "overloaded",
)
MOOD_TRANSITIONS = (
    "then", "later", "after that", "by evening", "at first", "but",
    "became", "eventually", "by afternoon", "went from",
)
_TRANSITION_PATTERN = re.compile(
    r"\b(?:" + "|".join(re.escape(term) for term in MOOD_TRANSITIONS) + r")\b",
    re.IGNORECASE,
)


def extract_journal_themes(text: str) -> list[JournalTheme]:
    """Extract explicit phrase evidence locally; journal text is never transmitted."""
    extracted: dict[str, list[JournalThemeEvidence]] = {
        theme: [] for theme in JOURNAL_THEME_TERMS
    }
    sentences = re.split(r"(?<=[.!?])\s+|\r?\n+", text)
    for sentence in sentences:
        sentence = sentence.strip()
        if not sentence:
            continue
        folded = sentence.casefold()
        for theme, terms in JOURNAL_THEME_TERMS.items():
            matches = list(
                dict.fromkeys(
                    term
                    for term in terms
                    if re.search(
                        r"(?<!\w)" + re.escape(term) + r"(?!\w)",
                        folded,
                    )
                )
            )
            if matches:
                extracted[theme].append(
                    JournalThemeEvidence(text=sentence, mentions=matches)
                )

    if _TRANSITION_PATTERN.search(text):
        shifts = []
        for sentence in sentences:
            moods = [
                mood.lower()
                for mood in JOURNAL_MOOD_TERMS
                if re.search(r"\b" + re.escape(mood) + r"\b", sentence, re.IGNORECASE)
            ]
            if _TRANSITION_PATTERN.search(sentence) and len(set(moods)) >= 2:
                shifts.append(
                    JournalThemeEvidence(
                        text=sentence.strip(),
                        mentions=list(dict.fromkeys(moods)),
                    )
                )
        if shifts:
            extracted["Mood changes mentioned"] = shifts

    return [
        JournalTheme(theme=theme, evidence=evidence)
        for theme, evidence in extracted.items()
        if evidence
    ]


def _entry_response(entry: JournalEntry) -> JournalEntryResponse:
    return JournalEntryResponse(
        entry_date=entry.entry_date,
        primary_mood=entry.primary_mood,
        feelings=entry.feelings,
        journal_text=entry.journal_text,
        skipped=entry.skipped,
        themes=extract_journal_themes(entry.journal_text),
    )


async def _today_for_user(user_id: UUID, session: AsyncSession) -> date:
    timezone_name = await session.scalar(
        select(User.timezone).where(User.id == user_id)
    )
    if timezone_name is None:
        raise HTTPException(status_code=404, detail="Account not found.")
    return datetime.now(ZoneInfo(timezone_name)).date()


async def list_journal(
    user_id: UUID,
    session: AsyncSession,
) -> JournalResponse:
    today = await _today_for_user(user_id, session)
    entries = list(
        await session.scalars(
            select(JournalEntry)
            .where(JournalEntry.user_id == user_id)
            .order_by(JournalEntry.entry_date.desc())
        )
    )
    entry_responses = [_entry_response(entry) for entry in entries]
    today_entry = next(
        (entry for entry in entry_responses if entry.entry_date == today),
        None,
    )
    mood_counts = Counter(
        entry.primary_mood
        for entry in entries
        if not entry.skipped and entry.primary_mood is not None
    )
    recurring_moods = [
        RecurringMood(name=mood, emoji=MOOD_EMOJI[mood], days=count)
        for mood, count in sorted(mood_counts.items(), key=lambda item: (-item[1], item[0]))
        if count >= 2
    ]
    theme_counts = Counter(
        theme.theme
        for entry in entry_responses
        for theme in entry.themes
    )
    recurring_themes = [
        RecurringTheme(theme=theme, days=count)
        for theme, count in sorted(theme_counts.items(), key=lambda item: (-item[1], item[0]))
        if count >= 2
    ]
    reflections = [
        f"You mentioned {item.theme.lower()} in {item.days} journal entries. "
        "If useful, notice what stands out to you—without assuming a cause."
        for item in recurring_themes[:3]
    ]
    return JournalResponse(
        today=JournalToday(
            date=today,
            entry=today_entry,
            show_checkin=today_entry is None,
            skipped=bool(today_entry and today_entry.skipped),
        ),
        moods=[MoodChoice(name=mood, emoji=MOOD_EMOJI[mood]) for mood in MOODS],
        entries=entry_responses,
        recurring_moods=recurring_moods,
        recurring_themes=recurring_themes,
        reflections=reflections,
    )


async def get_journal_entry(
    user_id: UUID,
    entry_date: date,
    session: AsyncSession,
) -> JournalEntryResponse:
    entry = await session.scalar(
        select(JournalEntry).where(
            JournalEntry.user_id == user_id,
            JournalEntry.entry_date == entry_date,
        )
    )
    if entry is None:
        raise HTTPException(status_code=404, detail="Journal entry not found.")
    return _entry_response(entry)


def _is_unique_violation(error: IntegrityError) -> bool:
    sqlstate = getattr(error.orig, "sqlstate", None) or getattr(
        error.orig,
        "pgcode",
        None,
    )
    return sqlstate == "23505"


async def create_journal_entry(
    user_id: UUID,
    entry_date: date,
    primary_mood: str,
    feelings: list[str],
    journal_text: str,
    session: AsyncSession,
) -> JournalResponse:
    try:
        async with session.begin():
            session.add(
                JournalEntry(
                    user_id=user_id,
                    entry_date=entry_date,
                    primary_mood=primary_mood,
                    feelings=feelings,
                    journal_text=journal_text,
                    skipped=False,
                )
            )
    except IntegrityError as error:
        if _is_unique_violation(error):
            raise HTTPException(
                status_code=409,
                detail="A journal entry already exists for this date.",
            ) from error
        raise
    return await list_journal(user_id, session)


async def save_journal_entry(
    user_id: UUID,
    entry_date: date,
    primary_mood: str,
    feelings: list[str],
    journal_text: str,
    session: AsyncSession,
) -> JournalResponse:
    async with session.begin():
        statement = insert(JournalEntry).values(
            user_id=user_id,
            entry_date=entry_date,
            primary_mood=primary_mood,
            feelings=feelings,
            journal_text=journal_text,
            skipped=False,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[JournalEntry.user_id, JournalEntry.entry_date],
            set_={
                "primary_mood": primary_mood,
                "feelings": feelings,
                "journal_text": journal_text,
                "skipped": False,
            },
        )
        await session.execute(statement)
    return await list_journal(user_id, session)


async def skip_journal_checkin(
    user_id: UUID,
    entry_date: date,
    session: AsyncSession,
) -> JournalResponse:
    async with session.begin():
        statement = insert(JournalEntry).values(
            user_id=user_id,
            entry_date=entry_date,
            primary_mood=None,
            feelings=[],
            journal_text="",
            skipped=True,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[JournalEntry.user_id, JournalEntry.entry_date],
            set_={"skipped": True},
            where=JournalEntry.skipped.is_(True),
        ).returning(JournalEntry.id)
        entry_id = await session.scalar(statement)
        if entry_id is None:
            raise HTTPException(
                status_code=409,
                detail="This day's journal entry is already complete.",
            )
    return await list_journal(user_id, session)


async def delete_journal_entry(
    user_id: UUID,
    entry_date: date,
    session: AsyncSession,
) -> JournalResponse:
    async with session.begin():
        entry = await session.scalar(
            select(JournalEntry)
            .where(
                JournalEntry.user_id == user_id,
                JournalEntry.entry_date == entry_date,
            )
            .with_for_update()
        )
        if entry is None:
            raise HTTPException(status_code=404, detail="Journal entry not found.")
        await session.delete(entry)
    return await list_journal(user_id, session)


async def get_mood_history(
    user_id: UUID,
    session: AsyncSession,
    *,
    start: date | None = None,
    end: date | None = None,
) -> MoodHistoryResponse:
    statement = (
        select(JournalEntry)
        .where(
            JournalEntry.user_id == user_id,
            JournalEntry.skipped.is_(False),
            JournalEntry.primary_mood.is_not(None),
        )
        .order_by(JournalEntry.entry_date)
    )
    if start is not None:
        statement = statement.where(JournalEntry.entry_date >= start)
    if end is not None:
        statement = statement.where(JournalEntry.entry_date <= end)
    entries = list(await session.scalars(statement))
    counts = Counter(entry.primary_mood for entry in entries)
    return MoodHistoryResponse(
        start=start,
        end=end,
        entries=[
            MoodHistoryEntry(
                entry_date=entry.entry_date,
                primary_mood=entry.primary_mood,
                feelings=entry.feelings,
            )
            for entry in entries
        ],
        totals=[
            MoodTotal(name=mood, emoji=MOOD_EMOJI[mood], days=counts.get(mood, 0))
            for mood in MOODS
        ],
    )

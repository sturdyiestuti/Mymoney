"""Request and response schemas for private journal and mood data."""

from datetime import date

from pydantic import Field, field_validator, model_validator

from backend.app.models.journal import MOODS
from backend.app.schemas.finance import FinanceInput


class JournalEntryInput(FinanceInput):
    primary_mood: str = Field(..., min_length=1, max_length=30)
    feelings: list[str] = Field(default_factory=list, max_length=15)
    journal_text: str = Field("", max_length=12_000)

    @field_validator("primary_mood")
    @classmethod
    def valid_primary_mood(cls, value: str) -> str:
        if value not in MOODS:
            raise ValueError("Choose a mood from the available options.")
        return value

    @model_validator(mode="after")
    def valid_feelings(self) -> "JournalEntryInput":
        if (
            any(feeling not in MOODS for feeling in self.feelings)
            or len(set(self.feelings)) != len(self.feelings)
            or self.primary_mood in self.feelings
        ):
            raise ValueError(
                "Additional feelings must be unique and different from the primary mood."
            )
        return self


class JournalThemeEvidence(FinanceInput):
    text: str
    mentions: list[str]


class JournalTheme(FinanceInput):
    theme: str
    evidence: list[JournalThemeEvidence]


class JournalEntryResponse(FinanceInput):
    entry_date: date
    primary_mood: str | None
    feelings: list[str]
    journal_text: str
    skipped: bool
    themes: list[JournalTheme]


class JournalToday(FinanceInput):
    date: date
    entry: JournalEntryResponse | None
    show_checkin: bool
    skipped: bool


class MoodChoice(FinanceInput):
    name: str
    emoji: str


class RecurringMood(FinanceInput):
    name: str
    emoji: str
    days: int


class RecurringTheme(FinanceInput):
    theme: str
    days: int


class JournalResponse(FinanceInput):
    today: JournalToday
    moods: list[MoodChoice]
    entries: list[JournalEntryResponse]
    recurring_moods: list[RecurringMood]
    recurring_themes: list[RecurringTheme]
    reflections: list[str]


class MoodHistoryEntry(FinanceInput):
    entry_date: date
    primary_mood: str
    feelings: list[str]


class MoodTotal(FinanceInput):
    name: str
    emoji: str
    days: int


class MoodHistoryResponse(FinanceInput):
    start: date | None
    end: date | None
    entries: list[MoodHistoryEntry]
    totals: list[MoodTotal]

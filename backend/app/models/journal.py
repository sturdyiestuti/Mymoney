"""Private per-user mood and journal entries."""

from datetime import date
from uuid import UUID as UUIDValue

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models.base import Base

MOODS = (
    "Amazing",
    "Happy",
    "Peaceful",
    "Neutral",
    "Sad",
    "Angry",
    "Confused",
    "Moody",
    "Sensitive",
    "Frustrated",
    "Tired",
    "Overwhelmed",
    "Anxious",
    "Excited",
    "Lonely",
    "Emotional",
)

MOOD_EMOJI = {
    "Amazing": "✨",
    "Happy": "😊",
    "Peaceful": "🌿",
    "Neutral": "😐",
    "Sad": "😔",
    "Angry": "😠",
    "Confused": "😕",
    "Moody": "🌦️",
    "Sensitive": "🫧",
    "Frustrated": "😣",
    "Tired": "😴",
    "Overwhelmed": "🫠",
    "Anxious": "😟",
    "Excited": "🤩",
    "Lonely": "🌙",
    "Emotional": "💗",
}


class JournalEntry(Base):
    __tablename__ = "journal_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    entry_date: Mapped[date] = mapped_column(Date, nullable=False)
    primary_mood: Mapped[str | None] = mapped_column(String(30), nullable=True)
    feelings: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    journal_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default="",
    )
    skipped: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "entry_date",
            name="uq_journal_entries_user_date",
        ),
        CheckConstraint(
            "jsonb_typeof(feelings) = 'array'",
            name="ck_journal_entries_feelings_array",
        ),
        CheckConstraint(
            "(skipped = true AND primary_mood IS NULL AND feelings = '[]'::jsonb "
            "AND journal_text = '') OR "
            "(skipped = false AND primary_mood IS NOT NULL)",
            name="ck_journal_entries_skip_state_valid",
        ),
        CheckConstraint(
            "primary_mood IS NULL OR primary_mood IN "
            "('Amazing', 'Happy', 'Peaceful', 'Neutral', 'Sad', 'Angry', "
            "'Confused', 'Moody', 'Sensitive', 'Frustrated', 'Tired', "
            "'Overwhelmed', 'Anxious', 'Excited', 'Lonely', 'Emotional')",
            name="ck_journal_entries_mood_valid",
        ),
        Index(
            "idx_journal_entries_user_mood_date",
            "user_id",
            "primary_mood",
            "entry_date",
        ),
    )

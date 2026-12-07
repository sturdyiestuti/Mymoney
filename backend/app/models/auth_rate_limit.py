"""Persistent, pseudonymous authentication rate-limit events."""

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models.base import Base


class AuthRateLimitEvent(Base):
    __tablename__ = "auth_rate_limit_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )

    __table_args__ = (
        CheckConstraint(
            "length(subject_hash) = 64",
            name="ck_auth_rate_limit_events_subject_hash_length",
        ),
        Index(
            "idx_auth_rate_events_scope_subject_created",
            "scope",
            "subject_hash",
            "created_at",
        ),
        Index("idx_auth_rate_events_created", "created_at"),
    )

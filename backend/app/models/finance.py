"""User-owned People, ledger, Spending, and Received models."""

from datetime import date, datetime
from uuid import UUID as UUIDValue

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models.base import Base

SPENDING_CATEGORIES = (
    "Transport",
    "Date",
    "Clothes",
    "Education",
    "Medicine",
    "Home",
    "Others",
    "Supplies",
    "Health",
    "Gift",
)


class Person(Base):
    __tablename__ = "people"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_archived: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        server_default="false",
    )

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_people_user_id_id"),
        CheckConstraint("length(btrim(name)) > 0", name="ck_people_name_not_blank"),
        Index(
            "uq_people_user_name_lower",
            "user_id",
            func.lower(name),
            unique=True,
        ),
        Index(
            "idx_people_user_archived_sort",
            "user_id",
            "is_archived",
            "sort_order",
            "id",
        ),
    )


class PeopleLedgerEntry(Base):
    __tablename__ = "people_ledger_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    person_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("clock_timestamp()"),
    )

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_people_ledger_user_id_id"),
        ForeignKeyConstraint(
            ["user_id", "person_id"],
            ["people.user_id", "people.id"],
            name="fk_people_ledger_owner_person",
            ondelete="CASCADE",
        ),
        CheckConstraint("amount <> 0", name="ck_people_ledger_amount_nonzero"),
        Index(
            "idx_people_ledger_user_person_created",
            "user_id",
            "person_id",
            "created_at",
            "id",
        ),
    )


class Spending(Base):
    __tablename__ = "spending"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    source_entry_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    import_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_spending_user_id_id"),
        UniqueConstraint(
            "user_id",
            "import_fingerprint",
            name="uq_spending_user_import_fingerprint",
        ),
        UniqueConstraint(
            "user_id",
            "source_entry_id",
            name="uq_spending_user_source_entry",
        ),
        ForeignKeyConstraint(
            ["user_id", "source_entry_id"],
            ["people_ledger_entries.user_id", "people_ledger_entries.id"],
            name="fk_spending_owner_people_entry",
            ondelete="CASCADE",
        ),
        CheckConstraint("amount > 0", name="ck_spending_amount_positive"),
        CheckConstraint(
            "category IN ('Transport', 'Date', 'Clothes', 'Education', 'Medicine', "
            "'Home', 'Others', 'Supplies', 'Health', 'Gift')",
            name="ck_spending_category_valid",
        ),
        CheckConstraint(
            "source_entry_id IS NULL OR category = 'Others'",
            name="ck_people_spending_category_others",
        ),
        Index("idx_spending_user_date_id", "user_id", "date", "id"),
        Index("idx_spending_user_category_date", "user_id", "category", "date"),
    )


class Received(Base):
    __tablename__ = "received"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")

    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_received_amount_positive"),
        Index("idx_received_user_date_id", "user_id", "date", "id"),
    )

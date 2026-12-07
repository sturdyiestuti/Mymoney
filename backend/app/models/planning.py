"""User-owned budgets, savings history, and loans."""

from datetime import date
from uuid import UUID as UUIDValue

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.models.base import Base


class Budget(Base):
    __tablename__ = "budgets"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    limit_amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    end_date: Mapped[date] = mapped_column(Date, nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_budgets_user_id_id"),
        CheckConstraint("length(btrim(name)) > 0", name="ck_budgets_name_not_blank"),
        CheckConstraint("limit_amount > 0", name="ck_budgets_limit_positive"),
        CheckConstraint("end_date >= start_date", name="ck_budgets_dates_valid"),
        Index("idx_budgets_user_period", "user_id", "start_date", "end_date"),
    )


class SavingsEntry(Base):
    __tablename__ = "savings_entries"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    budget_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    budget_name: Mapped[str | None] = mapped_column(String(60), nullable=True)

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_savings_entries_user_id_id"),
        ForeignKeyConstraint(
            ["user_id", "budget_id"],
            ["budgets.user_id", "budgets.id"],
            name="fk_savings_entries_owner_budget",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "kind IN ('deposit', 'withdrawal', 'budget_transfer')",
            name="ck_savings_entries_kind_valid",
        ),
        CheckConstraint("amount > 0", name="ck_savings_entries_amount_positive"),
        CheckConstraint(
            "(kind = 'budget_transfer' AND budget_id IS NOT NULL "
            "AND length(btrim(budget_name)) > 0) OR "
            "(kind <> 'budget_transfer' AND budget_id IS NULL AND budget_name IS NULL)",
            name="ck_savings_entries_budget_link_valid",
        ),
        Index("idx_savings_entries_user_date_id", "user_id", "date", "id"),
        Index("idx_savings_entries_user_budget", "user_id", "budget_id"),
    )


class Loan(Base):
    __tablename__ = "loans"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    kind: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default="borrowed",
    )
    lender: Mapped[str] = mapped_column(String(100), nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")

    __table_args__ = (
        UniqueConstraint("user_id", "id", name="uq_loans_user_id_id"),
        CheckConstraint(
            "kind IN ('borrowed', 'lent')",
            name="ck_loans_kind_valid",
        ),
        CheckConstraint("length(btrim(lender)) > 0", name="ck_loans_lender_not_blank"),
        CheckConstraint("amount > 0", name="ck_loans_amount_positive"),
        Index("idx_loans_user_date_id", "user_id", "date", "id"),
    )


class LoanRepayment(Base):
    __tablename__ = "loan_repayments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUIDValue] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    loan_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    amount: Mapped[int] = mapped_column(BigInteger, nullable=False)
    date: Mapped[date] = mapped_column(Date, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")

    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "loan_id"],
            ["loans.user_id", "loans.id"],
            name="fk_loan_repayments_owner_loan",
            ondelete="CASCADE",
        ),
        CheckConstraint("amount > 0", name="ck_loan_repayments_amount_positive"),
        Index("idx_loan_repayments_user_loan_date", "user_id", "loan_id", "date", "id"),
    )

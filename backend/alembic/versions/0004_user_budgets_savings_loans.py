"""Add user-owned budgets, savings history, and loans.

Revision ID: 0004_user_budgets_savings_loans
Revises: 0003_user_finance
Create Date: 2026-12-01
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0004_user_budgets_savings_loans"
down_revision: Union[str, Sequence[str], None] = "0003_user_finance"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "budgets",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("limit_amount", sa.BigInteger(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("end_date", sa.Date(), nullable=False),
        sa.UniqueConstraint("user_id", "id", name="uq_budgets_user_id_id"),
        sa.CheckConstraint(
            "length(btrim(name)) > 0",
            name="ck_budgets_name_not_blank",
        ),
        sa.CheckConstraint(
            "limit_amount > 0",
            name="ck_budgets_limit_positive",
        ),
        sa.CheckConstraint(
            "end_date >= start_date",
            name="ck_budgets_dates_valid",
        ),
    )
    op.create_index(
        "idx_budgets_user_period",
        "budgets",
        ["user_id", "start_date", "end_date"],
    )

    op.create_table(
        "savings_entries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("budget_id", sa.BigInteger(), nullable=True),
        sa.Column("budget_name", sa.String(length=60), nullable=True),
        sa.UniqueConstraint(
            "user_id",
            "id",
            name="uq_savings_entries_user_id_id",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "budget_id"],
            ["budgets.user_id", "budgets.id"],
            name="fk_savings_entries_owner_budget",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "kind IN ('deposit', 'withdrawal', 'budget_transfer')",
            name="ck_savings_entries_kind_valid",
        ),
        sa.CheckConstraint(
            "amount > 0",
            name="ck_savings_entries_amount_positive",
        ),
        sa.CheckConstraint(
            "(kind = 'budget_transfer' AND budget_id IS NOT NULL "
            "AND length(btrim(budget_name)) > 0) OR "
            "(kind <> 'budget_transfer' AND budget_id IS NULL AND budget_name IS NULL)",
            name="ck_savings_entries_budget_link_valid",
        ),
    )
    op.create_index(
        "idx_savings_entries_user_date_id",
        "savings_entries",
        ["user_id", "date", "id"],
    )
    op.create_index(
        "idx_savings_entries_user_budget",
        "savings_entries",
        ["user_id", "budget_id"],
    )

    op.create_table(
        "loans",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=20), nullable=False, server_default="borrowed"),
        sa.Column("lender", sa.String(length=100), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.UniqueConstraint("user_id", "id", name="uq_loans_user_id_id"),
        sa.CheckConstraint(
            "kind IN ('borrowed', 'lent')",
            name="ck_loans_kind_valid",
        ),
        sa.CheckConstraint(
            "length(btrim(lender)) > 0",
            name="ck_loans_lender_not_blank",
        ),
        sa.CheckConstraint(
            "amount > 0",
            name="ck_loans_amount_positive",
        ),
    )
    op.create_index("idx_loans_user_date_id", "loans", ["user_id", "date", "id"])

    op.create_table(
        "loan_repayments",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("loan_id", sa.BigInteger(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.ForeignKeyConstraint(
            ["user_id", "loan_id"],
            ["loans.user_id", "loans.id"],
            name="fk_loan_repayments_owner_loan",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "amount > 0",
            name="ck_loan_repayments_amount_positive",
        ),
    )
    op.create_index(
        "idx_loan_repayments_user_loan_date",
        "loan_repayments",
        ["user_id", "loan_id", "date", "id"],
    )


def downgrade() -> None:
    op.drop_index("idx_loan_repayments_user_loan_date", table_name="loan_repayments")
    op.drop_table("loan_repayments")
    op.drop_index("idx_loans_user_date_id", table_name="loans")
    op.drop_table("loans")
    op.drop_index("idx_savings_entries_user_budget", table_name="savings_entries")
    op.drop_index("idx_savings_entries_user_date_id", table_name="savings_entries")
    op.drop_table("savings_entries")
    op.drop_index("idx_budgets_user_period", table_name="budgets")
    op.drop_table("budgets")

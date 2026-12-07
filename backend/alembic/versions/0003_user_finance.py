"""Add user-owned People, ledger, Spending, and Received tables.

Revision ID: 0003_user_finance
Revises: 0002_auth_rate_limit_events
Create Date: 2026-12-01
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0003_user_finance"
down_revision: Union[str, Sequence[str], None] = "0002_auth_rate_limit_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "people",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(length=40), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default="false"),
        sa.UniqueConstraint("user_id", "id", name="uq_people_user_id_id"),
        sa.CheckConstraint(
            "length(btrim(name)) > 0",
            name="ck_people_name_not_blank",
        ),
    )
    op.create_index(
        "uq_people_user_name_lower",
        "people",
        ["user_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_index(
        "idx_people_user_archived_sort",
        "people",
        ["user_id", "is_archived", "sort_order", "id"],
    )

    op.create_table(
        "people_ledger_entries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("person_id", sa.BigInteger(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.UniqueConstraint("user_id", "id", name="uq_people_ledger_user_id_id"),
        sa.ForeignKeyConstraint(
            ["user_id", "person_id"],
            ["people.user_id", "people.id"],
            name="fk_people_ledger_owner_person",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("amount <> 0", name="ck_people_ledger_amount_nonzero"),
    )
    op.create_index(
        "idx_people_ledger_user_person_created",
        "people_ledger_entries",
        ["user_id", "person_id", "created_at", "id"],
    )

    op.create_table(
        "spending",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_entry_id", sa.BigInteger(), nullable=True),
        sa.UniqueConstraint("user_id", "id", name="uq_spending_user_id_id"),
        sa.UniqueConstraint(
            "user_id",
            "source_entry_id",
            name="uq_spending_user_source_entry",
        ),
        sa.ForeignKeyConstraint(
            ["user_id", "source_entry_id"],
            ["people_ledger_entries.user_id", "people_ledger_entries.id"],
            name="fk_spending_owner_people_entry",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint("amount > 0", name="ck_spending_amount_positive"),
        sa.CheckConstraint(
            "category IN ('Transport', 'Date', 'Clothes', 'Education', 'Medicine', "
            "'Home', 'Others', 'Supplies', 'Health', 'Gift')",
            name="ck_spending_category_valid",
        ),
        sa.CheckConstraint(
            "source_entry_id IS NULL OR category = 'Others'",
            name="ck_people_spending_category_others",
        ),
    )
    op.create_index(
        "idx_spending_user_date_id",
        "spending",
        ["user_id", "date", "id"],
    )
    op.create_index(
        "idx_spending_user_category_date",
        "spending",
        ["user_id", "category", "date"],
    )

    op.create_table(
        "received",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.CheckConstraint("amount > 0", name="ck_received_amount_positive"),
    )
    op.create_index(
        "idx_received_user_date_id",
        "received",
        ["user_id", "date", "id"],
    )


def downgrade() -> None:
    op.drop_index("idx_received_user_date_id", table_name="received")
    op.drop_table("received")
    op.drop_index("idx_spending_user_category_date", table_name="spending")
    op.drop_index("idx_spending_user_date_id", table_name="spending")
    op.drop_table("spending")
    op.drop_index(
        "idx_people_ledger_user_person_created",
        table_name="people_ledger_entries",
    )
    op.drop_table("people_ledger_entries")
    op.drop_index("idx_people_user_archived_sort", table_name="people")
    op.drop_index("uq_people_user_name_lower", table_name="people")
    op.drop_table("people")

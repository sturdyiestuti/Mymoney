"""Add user-owned private mood and journal entries.

Revision ID: 0005_user_journal_entries
Revises: 0004_user_budgets_savings_loans
Create Date: 2026-12-01
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0005_user_journal_entries"
down_revision: Union[str, Sequence[str], None] = "0004_user_budgets_savings_loans"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "journal_entries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("entry_date", sa.Date(), nullable=False),
        sa.Column("primary_mood", sa.String(length=30), nullable=True),
        sa.Column(
            "feelings",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("journal_text", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "skipped",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.UniqueConstraint(
            "user_id",
            "entry_date",
            name="uq_journal_entries_user_date",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(feelings) = 'array'",
            name="ck_journal_entries_feelings_array",
        ),
        sa.CheckConstraint(
            "(skipped = true AND primary_mood IS NULL AND feelings = '[]'::jsonb "
            "AND journal_text = '') OR "
            "(skipped = false AND primary_mood IS NOT NULL)",
            name="ck_journal_entries_skip_state_valid",
        ),
        sa.CheckConstraint(
            "primary_mood IS NULL OR primary_mood IN "
            "('Amazing', 'Happy', 'Peaceful', 'Neutral', 'Sad', 'Angry', "
            "'Confused', 'Moody', 'Sensitive', 'Frustrated', 'Tired', "
            "'Overwhelmed', 'Anxious', 'Excited', 'Lonely', 'Emotional')",
            name="ck_journal_entries_mood_valid",
        ),
    )
    op.create_index(
        "idx_journal_entries_user_mood_date",
        "journal_entries",
        ["user_id", "primary_mood", "entry_date"],
    )


def downgrade() -> None:
    op.drop_index("idx_journal_entries_user_mood_date", table_name="journal_entries")
    op.drop_table("journal_entries")

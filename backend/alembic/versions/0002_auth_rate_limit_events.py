"""Add persistent authentication rate-limit events.

Revision ID: 0002_auth_rate_limit_events
Revises: 0001_initial_identity
Create Date: 2026-12-01
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0002_auth_rate_limit_events"
down_revision: Union[str, Sequence[str], None] = "0001_initial_identity"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "auth_rate_limit_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("subject_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "length(subject_hash) = 64",
            name="ck_auth_rate_limit_events_subject_hash_length",
        ),
    )
    op.create_index(
        "idx_auth_rate_events_scope_subject_created",
        "auth_rate_limit_events",
        ["scope", "subject_hash", "created_at"],
    )
    op.create_index(
        "idx_auth_rate_events_created",
        "auth_rate_limit_events",
        ["created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_auth_rate_events_created",
        table_name="auth_rate_limit_events",
    )
    op.drop_index(
        "idx_auth_rate_events_scope_subject_created",
        table_name="auth_rate_limit_events",
    )
    op.drop_table("auth_rate_limit_events")

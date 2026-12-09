"""Add isolated demo workspaces and statement-import deduplication.

Revision ID: 0006_demo_import_dedupe
Revises: 0005_user_journal_entries
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0006_demo_import_dedupe"
down_revision: Union[str, Sequence[str], None] = "0005_user_journal_entries"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "demo_workspaces",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "expires_at > last_active_at",
            name="ck_demo_workspaces_expiry_after_activity",
        ),
    )
    op.create_index(
        "idx_demo_workspaces_expiry",
        "demo_workspaces",
        ["expires_at"],
    )
    op.add_column(
        "spending",
        sa.Column("import_fingerprint", sa.String(length=64), nullable=True),
    )
    op.create_unique_constraint(
        "uq_spending_user_import_fingerprint",
        "spending",
        ["user_id", "import_fingerprint"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_spending_user_import_fingerprint",
        "spending",
        type_="unique",
    )
    op.drop_column("spending", "import_fingerprint")
    op.drop_index("idx_demo_workspaces_expiry", table_name="demo_workspaces")
    op.drop_table("demo_workspaces")

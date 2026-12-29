"""telegram chats and proposals

Revision ID: a94b1e7c5d28
Revises: f2c60d9b3a17
Create Date: 2026-12-29 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "a94b1e7c5d28"
down_revision: Union[str, Sequence[str], None] = "f2c60d9b3a17"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "telegram_chats",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=True),
        sa.Column("recent", postgresql.JSONB(), server_default=sa.text("'[]'"), nullable=False),
        sa.Column("recent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_update_id", sa.BigInteger(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_telegram_chats_user_id_users"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], name=op.f("fk_telegram_chats_workspace_id_workspaces"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_telegram_chats")),
    )
    op.create_table(
        "telegram_proposals",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("proposals", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_telegram_proposals_user_id_users"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], name=op.f("fk_telegram_proposals_workspace_id_workspaces"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_telegram_proposals")),
    )
    op.create_index(op.f("ix_telegram_proposals_user_id"), "telegram_proposals", ["user_id"])
    # Only FastAPI reads these tables (see the first migration).
    op.execute("ALTER TABLE telegram_chats ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE telegram_proposals ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_table("telegram_proposals")
    op.drop_table("telegram_chats")

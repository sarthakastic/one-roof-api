"""ai calls

Revision ID: c41e7d90ab52
Revises: b7d2f1a94c30
Create Date: 2026-12-28 12:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c41e7d90ab52"
down_revision: Union[str, Sequence[str], None] = "b7d2f1a94c30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ai_calls",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("workspace_id", sa.UUID(), nullable=False),
        sa.Column("feature", sa.String(length=30), nullable=False),
        sa.Column("model", sa.String(length=80), nullable=False),
        sa.Column(
            "status",
            sa.Enum("started", "ok", "failed", name="ai_call_status", native_enum=False, length=20),
            nullable=False,
        ),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_ai_calls_user_id_users"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], name=op.f("fk_ai_calls_workspace_id_workspaces"), ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ai_calls")),
    )
    op.create_index("ix_ai_calls_user_id_created_at", "ai_calls", ["user_id", "created_at"])
    # Only FastAPI reads this table (see the first migration).
    op.execute("ALTER TABLE ai_calls ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.drop_index("ix_ai_calls_user_id_created_at", table_name="ai_calls")
    op.drop_table("ai_calls")

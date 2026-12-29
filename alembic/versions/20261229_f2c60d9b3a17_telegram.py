"""telegram link codes

Revision ID: f2c60d9b3a17
Revises: e8b41f7c2d90
Create Date: 2026-12-29 10:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f2c60d9b3a17"
down_revision: Union[str, Sequence[str], None] = "e8b41f7c2d90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Connected chats go in user_integrations, whose provider is plain text and needs no change.
    op.create_table(
        "telegram_link_codes",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_telegram_link_codes_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_telegram_link_codes")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_telegram_link_codes_code_hash")),
    )
    # Only FastAPI reads this table (see the first migration).
    op.execute("ALTER TABLE telegram_link_codes ENABLE ROW LEVEL SECURITY")


def downgrade() -> None:
    op.execute("DELETE FROM user_integrations WHERE provider = 'telegram'")
    op.drop_table("telegram_link_codes")

"""demo users

Revision ID: c5e83a2f7d14
Revises: a94b1e7c5d28
Create Date: 2026-12-29 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c5e83a2f7d14"
down_revision: Union[str, Sequence[str], None] = "a94b1e7c5d28"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("is_demo", sa.Boolean(), server_default=sa.text("false"), nullable=False)
    )


def downgrade() -> None:
    op.drop_column("users", "is_demo")

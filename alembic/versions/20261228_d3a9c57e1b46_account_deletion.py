"""account deletion

Revision ID: d3a9c57e1b46
Revises: c41e7d90ab52
Create Date: 2026-12-28 18:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d3a9c57e1b46"
down_revision: Union[str, Sequence[str], None] = "c41e7d90ab52"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "deleted_at")

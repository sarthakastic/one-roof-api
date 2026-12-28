"""row security on alembic_version, and an index for the daily limit

Revision ID: e8b41f7c2d90
Revises: d3a9c57e1b46
Create Date: 2026-12-28 21:00:00

"""
from typing import Sequence, Union

from alembic import op

revision: str = "e8b41f7c2d90"
down_revision: Union[str, Sequence[str], None] = "d3a9c57e1b46"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Alembic makes this table itself, so it missed what the other migrations do for theirs.
    op.execute("ALTER TABLE alembic_version ENABLE ROW LEVEL SECURITY")
    op.create_index("ix_activity_logs_actor_id_created_at", "activity_logs", ["actor_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_activity_logs_actor_id_created_at", table_name="activity_logs")
    op.execute("ALTER TABLE alembic_version DISABLE ROW LEVEL SECURITY")

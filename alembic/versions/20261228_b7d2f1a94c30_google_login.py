"""google login: optional phone, private email

Revision ID: b7d2f1a94c30
Revises: 96844583c622
Create Date: 2026-12-28

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7d2f1a94c30'
down_revision: Union[str, Sequence[str], None] = '96844583c622'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column('users', sa.Column('email', sa.String(length=320), nullable=True))
    op.alter_column('users', 'phone', existing_type=sa.String(length=20), nullable=True)


def downgrade() -> None:
    """Downgrade schema. Fails, on purpose, while anyone has an account without a phone."""
    op.alter_column('users', 'phone', existing_type=sa.String(length=20), nullable=False)
    op.drop_column('users', 'email')

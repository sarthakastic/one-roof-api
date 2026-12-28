import enum
import uuid
from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, Enum, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class PresenceStatus(str, enum.Enum):
    available = "available"
    busy = "busy"
    dnd = "dnd"


class Presence(TimestampMixin, Base):
    """What someone last said about themselves in one flat. Being away is an AwayPeriod."""

    __tablename__ = "presence"

    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    # Empty means they haven't said.
    status: Mapped[PresenceStatus | None] = mapped_column(
        Enum(PresenceStatus, name="presence_status", native_enum=False, length=20)
    )
    message: Mapped[str | None] = mapped_column(String(100))
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AwayPeriod(TimestampMixin, Base):
    """Days someone isn't at the flat, both ends included. Cancelled, never deleted."""

    __tablename__ = "away_periods"
    __table_args__ = (Index("ix_away_periods_workspace_id_ends_on", "workspace_id", "ends_on"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    starts_on: Mapped[date] = mapped_column(Date, nullable=False)
    ends_on: Mapped[date] = mapped_column(Date, nullable=False)
    note: Mapped[str | None] = mapped_column(String(100))
    # Whether flatmates are asked to cover their chores.
    cover_chores: Mapped[bool] = mapped_column(Boolean, nullable=False)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

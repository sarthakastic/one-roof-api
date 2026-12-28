import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class Repeat(str, enum.Enum):
    once = "once"
    daily = "daily"
    weekly = "weekly"
    monthly = "monthly"


class TurnStatus(str, enum.Enum):
    # Waiting. The due date decides whether it shows as upcoming, to do or overdue.
    pending = "pending"
    # Pulled into "to do" before its due date.
    todo = "todo"
    doing = "doing"
    done = "done"
    skipped = "skipped"


OPEN_STATUSES = (TurnStatus.pending, TurnStatus.todo, TurnStatus.doing)


class Chore(TimestampMixin, Base):
    """What needs doing and how often. Archived, never deleted."""

    __tablename__ = "chores"
    __table_args__ = (Index("ix_chores_workspace_id", "workspace_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(500))
    repeat: Mapped[Repeat] = mapped_column(
        Enum(Repeat, name="chore_repeat", native_enum=False, length=20), nullable=False
    )
    # Every N days, weeks or months.
    interval: Mapped[int] = mapped_column(Integer, nullable=False)
    # Weekly chores only. Monday is 0.
    weekdays: Mapped[list[int]] = mapped_column(ARRAY(SmallInteger), nullable=False)
    # The first possible due date. Monthly chores repeat on its day of the month.
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Turns exist for every due date up to here.
    generated_through: Mapped[date | None] = mapped_column(Date)
    # Whose turn it is on the first date after that.
    next_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ChoreRotation(Base):
    """Who does a chore, in order. Nobody means anyone can; one person means it's always theirs."""

    __tablename__ = "chore_rotation"
    __table_args__ = (Index("ix_chore_rotation_user_id", "user_id"),)

    chore_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chores.id", ondelete="RESTRICT"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)


class ChoreTurn(TimestampMixin, Base):
    """A chore on one due date."""

    __tablename__ = "chore_turns"
    __table_args__ = (
        UniqueConstraint("chore_id", "due_date", name="uq_chore_turns_chore_id_due_date"),
        Index("ix_chore_turns_workspace_id_status", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    chore_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chores.id", ondelete="RESTRICT"), nullable=False
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    due_date: Mapped[date] = mapped_column(Date, nullable=False)
    # Whose turn the rotation says it is. Stays put when someone covers, so the order holds.
    rotation_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    # Who is actually expected to do it.
    assignee_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    # Set when someone is away: whose turn this would have been, who has been asked to cover it,
    # and who already said no. Once someone takes it, only the first one stays.
    covering_for_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    suggested_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    declined_by: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, default=list, server_default=text("'{}'")
    )
    status: Mapped[TurnStatus] = mapped_column(
        Enum(TurnStatus, name="chore_turn_status", native_enum=False, length=20), nullable=False
    )
    closed_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

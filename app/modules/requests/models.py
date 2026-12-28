import enum
import uuid
from datetime import date, datetime, time

from sqlalchemy import Date, DateTime, Enum, ForeignKey, Index, String, Time
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class RequestStatus(str, enum.Enum):
    open = "open"
    accepted = "accepted"
    done = "done"
    cancelled = "cancelled"


ACTIVE_STATUSES = (RequestStatus.open, RequestStatus.accepted)


class FavorRequest(TimestampMixin, Base):
    """A one-off favor someone asks their flatmates for. Closed, never deleted."""

    __tablename__ = "favor_requests"
    __table_args__ = (Index("ix_favor_requests_workspace_id_status", "workspace_id", "status"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(500))
    needed_by: Mapped[date | None] = mapped_column(Date)
    # On the flat's clock, and only together with a date.
    needed_time: Mapped[time | None] = mapped_column(Time)
    status: Mapped[RequestStatus] = mapped_column(
        Enum(RequestStatus, name="favor_request_status", native_enum=False, length=20),
        nullable=False,
        default=RequestStatus.open,
    )
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    # Who was asked. Empty means everyone, including after that person said no.
    asked_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    helper_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

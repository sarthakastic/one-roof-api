import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Enum, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class PropertyType(str, enum.Enum):
    apartment = "apartment"
    house = "house"
    pg = "pg"
    hostel = "hostel"
    other = "other"


class MemberRole(str, enum.Enum):
    admin = "admin"
    member = "member"


class LeftReason(str, enum.Enum):
    left = "left"
    removed = "removed"


class Workspace(TimestampMixin, Base):
    """A flat. Archived when the last person leaves, never deleted."""

    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    property_type: Mapped[PropertyType] = mapped_column(
        Enum(PropertyType, name="property_type", native_enum=False, length=20), nullable=False
    )
    city: Mapped[str] = mapped_column(String(60), nullable=False)
    resident_count: Mapped[int] = mapped_column(Integer, nullable=False)
    address: Mapped[str | None] = mapped_column(String(300))
    timezone: Mapped[str] = mapped_column(String(50), nullable=False, default="Asia/Kolkata")
    created_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceMember(TimestampMixin, Base):
    """One stay in a flat. Rejoining adds a new row, so every stay stays on record."""

    __tablename__ = "workspace_members"
    __table_args__ = (
        Index(
            "uq_workspace_members_active",
            "workspace_id",
            "user_id",
            unique=True,
            postgresql_where=text("left_at IS NULL"),
        ),
        Index("ix_workspace_members_user_id", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="RESTRICT"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[MemberRole] = mapped_column(
        Enum(MemberRole, name="member_role", native_enum=False, length=20), nullable=False
    )
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    left_reason: Mapped[LeftReason | None] = mapped_column(
        Enum(LeftReason, name="left_reason", native_enum=False, length=20)
    )
    # The flat's name, type and city when this stay ended.
    left_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Set when the person removes a past flat from their own dashboard.
    hidden_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

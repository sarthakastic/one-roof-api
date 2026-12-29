import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Enum, ForeignKey, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, TimestampMixin


class User(TimestampMixin, Base):
    __tablename__ = "users"

    # Same value as Supabase auth.users.id (the JWT `sub`); no FK across schemas.
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    # Everyone has a phone (WhatsApp login), an email (Google login) or both.
    phone: Mapped[str | None] = mapped_column(String(20), unique=True)
    phone_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Private: only its owner sees it. Never used to find an account; the id does that.
    email: Mapped[str | None] = mapped_column(String(320))
    name: Mapped[str | None] = mapped_column(String(50))
    avatar_url: Mapped[str | None] = mapped_column(Text)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Personal details are gone, but the row stays because the flats' history points to it.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Someone trying a sample flat without logging in, or one of its made-up flatmates.
    is_demo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )

    integrations: Mapped[list["UserIntegration"]] = relationship(
        back_populates="user", cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def needs_profile(self) -> bool:
        return not self.name


class IntegrationProvider(str, enum.Enum):
    whatsapp = "whatsapp"
    # external_id is the private chat with the bot.
    telegram = "telegram"


class UserIntegration(TimestampMixin, Base):
    __tablename__ = "user_integrations"
    __table_args__ = (
        UniqueConstraint("provider", "external_id", name="uq_user_integrations_provider_external_id"),
        UniqueConstraint("user_id", "provider", name="uq_user_integrations_user_id_provider"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[IntegrationProvider] = mapped_column(
        Enum(IntegrationProvider, name="integration_provider", native_enum=False, length=20),
        nullable=False,
    )
    external_id: Mapped[str] = mapped_column(String(64), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opted_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="integrations")

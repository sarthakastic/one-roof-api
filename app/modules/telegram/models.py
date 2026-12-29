import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class TelegramLinkCode(Base):
    """A one-time code that connects a Telegram chat to an account. The chat itself is a UserIntegration."""

    __tablename__ = "telegram_link_codes"

    # One per person: asking again replaces the last one.
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Only a hash, so reading the database isn't enough to use one.
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TelegramChat(Base):
    """What the bot has to remember between messages. Goes when the person disconnects."""

    __tablename__ = "telegram_chats"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    # Which flat messages are about. Only asked when someone lives in more than one.
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE")
    )
    # The end of the chat, for follow-ups like "no, give it to Priya". Emptied soon after.
    recent: Mapped[list[dict[str, str]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    recent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Telegram repeats a message when an answer is slow. It shouldn't be handled twice.
    last_update_id: Mapped[int | None] = mapped_column(BigInteger)


class TelegramProposal(Base):
    """Changes shown with Approve and No. Deleted once answered."""

    __tablename__ = "telegram_proposals"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    proposals: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

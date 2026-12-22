import enum
import uuid

from sqlalchemy import Enum, String, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin


class MessagePurpose(str, enum.Enum):
    auth_otp = "auth_otp"


class MessageStatus(str, enum.Enum):
    accepted = "accepted"
    sent = "sent"
    delivered = "delivered"
    read = "read"
    failed = "failed"


class WhatsAppMessageLog(TimestampMixin, Base):
    """One row per outbound WhatsApp message. Never stores message content (OTPs)."""

    __tablename__ = "whatsapp_message_logs"

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    wa_message_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    to_phone: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    purpose: Mapped[MessagePurpose] = mapped_column(
        Enum(MessagePurpose, name="message_purpose", native_enum=False, length=30), nullable=False
    )
    status: Mapped[MessageStatus] = mapped_column(
        Enum(MessageStatus, name="message_status", native_enum=False, length=20), nullable=False
    )
    error_code: Mapped[str | None] = mapped_column(String(32))
    error_message: Mapped[str | None] = mapped_column(Text)

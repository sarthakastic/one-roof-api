import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.core.ids import RowId


class NotificationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    workspace_id: uuid.UUID
    action: str
    data: dict[str, Any]
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationItem]
    next_cursor: int | None


class UnreadCount(BaseModel):
    count: int


class MarkRead(BaseModel):
    # The newest one the person has seen, so any that arrive meanwhile stay unread.
    up_to: RowId

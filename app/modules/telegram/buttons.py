"""Buttons under messages. Telegram sends back their data, at most 64 characters, on a tap.

Anyone can make up that data, so it only says what to do. taps.py decides whether they may.
"""

import uuid
from typing import Any

from app.core.config import get_settings
from app.modules.notifications.models import Notification

Row = list[dict[str, Any]]


def button(text: str, *data: object) -> dict[str, Any]:
    parts = [d.hex if isinstance(d, uuid.UUID) else str(d) for d in data]
    return {"text": text, "callback_data": ":".join(parts)}


def keyboard(*rows: Row) -> dict[str, Any]:
    site = get_settings().site_url
    # Telegram refuses buttons that point to localhost.
    link = [[{"text": "Open One Roof", "url": site}]] if site.startswith("https://") else []
    return {"inline_keyboard": [*rows, *link]}


def helping(request_id: uuid.UUID) -> Row:
    return [button("Done", "f", "done", request_id), button("Can't do it", "f", "release", request_id)]


def for_notification(notification: Notification) -> list[Row]:
    action, data = notification.action, notification.data
    if action == "request.asked_you":
        request_id = uuid.UUID(data["request_id"])
        return [[button("Accept", "f", "accept", request_id), button("Decline", "f", "decline", request_id)]]
    if action in ("request.created", "request.needs_someone"):
        return [[button("I'll help", "f", "accept", uuid.UUID(data["request_id"]))]]
    if action == "chore.given":
        turn = (uuid.UUID(data["chore_id"]), data["due_date"])
        return [[button("Done", "t", "done", *turn), button("Can't do it", "t", "leave", *turn)]]
    if action == "chore.cover_asked":
        return [[button("I'll cover", "c", "yes", notification.id), button("I can't", "c", "no", notification.id)]]
    return []

"""What each notification says. The website's version is in src/lib/notifications.ts."""

import datetime as dt
from typing import Any


def _join(parts: list[str]) -> str:
    return "".join(parts) if len(parts) < 2 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _day(date: str) -> str:
    day = dt.date.fromisoformat(date)
    return f"{day:%a}, {day.day} {day:%b}"


def _clock(time: str) -> str:
    at = dt.time.fromisoformat(time)
    return f"{at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}"


def _event(action: str, data: dict[str, Any], who: str) -> str:
    title = f"“{data['title']}”"
    when = _day(data["date"]) + (f", {_clock(data['time'])}" if data.get("time") else "")
    if action == "event.added":
        return f"{who} added {title} for {when}"
    if action == "event.cancelled":
        return f"{who} cancelled {title} ({when})"
    changes = data["changes"]
    it = "it" if "title" in changes else title
    parts = []
    if "title" in changes:
        parts.append(f"renamed “{data['old_title']}” to {title}")
    if "date" in changes or "time" in changes:
        parts.append(f"moved {it} to {when}")
    if "notes" in changes:
        parts.append(f"changed the notes for {it}")
    return f"{who} {_join(parts)}"


def _sentence(action: str, data: dict[str, Any]) -> str:
    who, flat = data["actor_name"], data["workspace_name"]
    if action.startswith("event."):
        return _event(action, data, who)
    title, member = data.get("title"), data.get("member_name")
    quoted, titles = f"“{title}”", _join(data.get("titles", []))
    turns = f" ({data['count']} turns)" if data.get("count", 1) > 1 else ""
    sentences = {
        "request.created": f"{who} needs a hand: {quoted}",
        "request.asked_you": f"{who} asked you: {quoted}",
        "request.accepted": f"{who} will help with {quoted}",
        "request.declined": f"{who} can't do {quoted}. Everyone can offer now.",
        "request.released": f"{who} can't do {quoted} after all. Everyone can offer now.",
        "request.needs_someone": f"{member} still needs a hand: {quoted}",
        "request.done": f"{who} did {quoted}",
        "request.confirmed": f"{who} marked {quoted} as done. Thanks for helping!",
        "request.cancelled": f"{who} no longer needs {quoted}",
        "request.reopened": f"{who} reopened {quoted}",
        "request.closed_on_leaving": f"{member} left the flat, so {quoted} is no longer needed",
        "request.reopened_on_leaving": f"{member} left the flat, so {quoted} needs someone else",
        "chore.given": f"{who} gave you the chore {title}",
        "chore.cover_asked": f"{who} will be away. Can you cover {titles}{turns}?",
        "chore.covered": f"{member} will cover {title} for you{turns}",
        "chore.nobody_to_cover": f"Nobody is free to cover {titles} while {who} is away{turns}",
        "member.removed": f"{who} removed you from {flat}",
    }
    text = sentences.get(action, f"Something changed in {flat}")
    if action == "chore.given" and data.get("due_date"):
        text += f", due {_day(data['due_date'])}"
    return text


def describe(action: str, data: dict[str, Any]) -> str:
    """The flat's name comes first, because one chat gets news from all of someone's flats."""
    return f"{data['workspace_name']}\n{_sentence(action, data)}"

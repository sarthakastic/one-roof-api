"""Pure date rules for repeating chores."""

import calendar
from collections.abc import Iterator
from datetime import date, timedelta
from itertools import count

from app.modules.chores.models import Repeat


def due_dates(
    repeat: Repeat, interval: int, weekdays: list[int], start: date, since: date
) -> Iterator[date]:
    """Due dates on or after `since`, in order. Endless unless the chore happens once.

    Dates are always counted from `start`, so skipping ahead never shifts the pattern.
    """
    since = max(since, start)
    match repeat:
        case Repeat.once:
            if start >= since:
                yield start
        case Repeat.daily:
            steps = -(-(since - start).days // interval)
            for n in count(steps):
                yield start + timedelta(days=n * interval)
        case Repeat.weekly:
            first_monday = start - timedelta(days=start.weekday())
            weeks = (since - first_monday).days // 7
            for n in count(weeks // interval):
                monday = first_monday + timedelta(weeks=n * interval)
                for weekday in sorted(weekdays):
                    due = monday + timedelta(days=weekday)
                    if due >= since:
                        yield due
        case Repeat.monthly:
            months = (since.year - start.year) * 12 + since.month - start.month
            for n in count(months // interval):
                due = _add_months(start, n * interval)
                if due >= since:
                    yield due


def _add_months(start: date, months: int) -> date:
    """Same day of the month, or the last day of shorter months."""
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    month += 1
    return date(year, month, min(start.day, calendar.monthrange(year, month)[1]))

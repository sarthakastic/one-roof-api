from datetime import date
from itertools import islice

import pytest

from app.modules.chores.models import Repeat
from app.modules.chores.recurrence import due_dates


def first(n, repeat, start, *, interval=1, weekdays=(), since=None):
    dates = due_dates(repeat, interval, list(weekdays), start, since or start)
    return [d.isoformat() for d in islice(dates, n)]


def test_once():
    assert first(5, Repeat.once, date(2026, 12, 25)) == ["2026-12-25"]
    assert first(5, Repeat.once, date(2026, 12, 25), since=date(2026, 12, 26)) == []


def test_every_third_day_keeps_its_pattern_when_skipping_ahead():
    start = date(2026, 12, 30)
    assert first(3, Repeat.daily, start, interval=3) == ["2026-12-30", "2027-01-02", "2027-01-05"]
    assert first(2, Repeat.daily, start, interval=3, since=date(2027, 1, 3)) == [
        "2027-01-05",
        "2027-01-08",
    ]


def test_weekly_starts_on_the_first_matching_day():
    # Tuesday start; Monday and Thursday.
    assert first(3, Repeat.weekly, date(2026, 12, 22), weekdays=[3, 0]) == [
        "2026-12-24",
        "2026-12-28",
        "2026-12-31",
    ]


def test_every_second_week():
    start = date(2026, 12, 22)
    assert first(3, Repeat.weekly, start, interval=2, weekdays=[1]) == [
        "2026-12-22",
        "2027-01-05",
        "2027-01-19",
    ]
    # The week in between is an off week.
    assert first(1, Repeat.weekly, start, interval=2, weekdays=[1], since=date(2026, 12, 23)) == [
        "2027-01-05"
    ]


@pytest.mark.parametrize(("year", "last"), [(2027, "2027-02-28"), (2028, "2028-02-29")])
def test_monthly_on_the_31st_uses_the_last_day_and_recovers(year, last):
    assert first(3, Repeat.monthly, date(year, 1, 31)) == [
        f"{year}-01-31",
        last,
        f"{year}-03-31",
    ]


def test_every_third_month_across_a_year():
    assert first(2, Repeat.monthly, date(2026, 11, 5), interval=3, since=date(2026, 11, 6)) == [
        "2027-02-05",
        "2027-05-05",
    ]

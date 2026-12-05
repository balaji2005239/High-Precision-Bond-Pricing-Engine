"""Pure calendar-date arithmetic (no holidays)."""
from __future__ import annotations

from datetime import date

_DIM = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)  # non-leap month lengths, index = month - 1


def is_leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def days_in_month(year: int, month: int) -> int:
    if month == 2 and (year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)):
        return 29
    return _DIM[month - 1]


def is_end_of_month(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


def add_months(d: date, months: int, eom: bool = False) -> date:
    """Shift ``d`` by ``months``.

    The day is clamped to the target month's length. With ``eom`` set, a date that is the last
    day of its month stays the last day of the target month (end-of-month rule).
    Always shift from a fixed anchor date (never iteratively) to avoid day-of-month drift.
    """
    total = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    dim = days_in_month(year, month)
    day = d.day
    if day > dim or (eom and day == days_in_month(d.year, d.month)):
        day = dim
    return date(year, month, day)


def contains_feb29(start: date, end: date) -> bool:
    """True if 29 February lies in the half-open accrual interval [start, end)."""
    for year in range(start.year, end.year + 1):
        if is_leap(year) and start <= date(year, 2, 29) < end:
            return True
    return False

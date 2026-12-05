"""Day-count conventions.

``year_fraction`` is the single entry point. ACT/ACT ICMA needs the reference (quasi-coupon)
period and the coupon frequency; every other convention ignores them.

30/360 US here is the ISDA 2006 "Bond Basis" rule (4.16(f)); it matches QuantLib's
``Thirty360.BondBasis``.
"""
from __future__ import annotations

from datetime import date
from enum import StrEnum

from ..dates.arith import add_months, contains_feb29, is_leap
from ..errors import ValidationError


class DayCount(StrEnum):
    THIRTY_360_US = "THIRTY_360_US"
    THIRTY_E_360 = "THIRTY_E_360"
    ACT_360 = "ACT_360"
    ACT_365F = "ACT_365F"
    ACT_ACT_ISDA = "ACT_ACT_ISDA"
    ACT_ACT_ICMA = "ACT_ACT_ICMA"
    ACT_ACT_INDIA = "ACT_ACT_INDIA"


def actual_days(d1: date, d2: date) -> int:
    return (d2 - d1).days


def thirty_360_days(d1: date, d2: date, european: bool) -> int:
    dd1, dd2 = d1.day, d2.day
    if european:
        dd1, dd2 = min(dd1, 30), min(dd2, 30)
    else:  # Bond Basis
        dd1 = min(dd1, 30)
        if dd2 == 31 and dd1 == 30:
            dd2 = 30
    return 360 * (d2.year - d1.year) + 30 * (d2.month - d1.month) + (dd2 - dd1)


def _act_act_isda(d1: date, d2: date) -> float:
    if d1.year == d2.year:
        return (d2 - d1).days / (366 if is_leap(d1.year) else 365)
    year_end = date(d1.year + 1, 1, 1)
    year_start = date(d2.year, 1, 1)
    first = (year_end - d1).days / (366 if is_leap(d1.year) else 365)
    last = (d2 - year_start).days / (366 if is_leap(d2.year) else 365)
    return first + (d2.year - d1.year - 1) + last


def _icma(d1: date, d2: date, ref_start: date, ref_end: date, freq: int) -> float:
    """ACT/ACT ICMA (Rule 251). Dates outside the reference period are measured on the
    adjacent notional periods of equal length, so the fraction is additive across periods."""
    months = 12 // freq

    def within(a: date, b: date, rs: date, re: date) -> float:
        return actual_days(a, b) / (freq * actual_days(rs, re))

    if actual_days(ref_start, ref_end) <= 0:
        raise ValidationError("ACT/ACT ICMA reference period must be positive")
    if d2 <= ref_end:
        if d1 >= ref_start:
            return within(d1, d2, ref_start, ref_end)
        prev_start = add_months(ref_start, -months)
        if d2 > ref_start:
            return within(d1, ref_start, prev_start, ref_start) + within(ref_start, d2, ref_start, ref_end)
        return within(d1, d2, prev_start, ref_start)
    total = _icma(d1, ref_end, ref_start, ref_end, freq)
    i = 0
    while True:
        new_start = add_months(ref_end, months * i)
        new_end = add_months(ref_end, months * (i + 1))
        if d2 < new_end:
            break
        total += 1.0 / freq
        i += 1
    return total + within(new_start, d2, new_start, new_end)


def year_fraction(
    dc: DayCount,
    d1: date,
    d2: date,
    ref_start: date | None = None,
    ref_end: date | None = None,
    freq: int | None = None,
) -> float:
    """Year fraction between ``d1`` and ``d2`` (``d2 >= d1``)."""
    if d2 < d1:
        raise ValidationError(f"end date {d2} is before start date {d1}")
    if d1 == d2:
        return 0.0
    if dc is DayCount.THIRTY_360_US:
        return thirty_360_days(d1, d2, european=False) / 360.0
    if dc is DayCount.THIRTY_E_360:
        return thirty_360_days(d1, d2, european=True) / 360.0
    if dc is DayCount.ACT_360:
        return actual_days(d1, d2) / 360.0
    if dc is DayCount.ACT_365F:
        return actual_days(d1, d2) / 365.0
    if dc is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(d1, d2)
    if dc is DayCount.ACT_ACT_INDIA:
        # SEBI: actual days; a period that contains 29 Feb is reckoned over 366 days.
        return actual_days(d1, d2) / (366.0 if contains_feb29(d1, d2) else 365.0)
    if dc is DayCount.ACT_ACT_ICMA:
        if ref_start is None or ref_end is None or not freq:
            raise ValidationError("ACT/ACT ICMA needs ref_start, ref_end and freq")
        return _icma(d1, d2, ref_start, ref_end, freq)
    raise ValidationError(f"unknown day count {dc!r}")

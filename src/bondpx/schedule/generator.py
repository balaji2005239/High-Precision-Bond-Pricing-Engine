"""Cash-flow schedule generation.

Dates roll *backward* from maturity (anchored on the maturity date, never iteratively) so the
only irregular period is the first one. Accrual uses unadjusted dates; payment uses the
business-day-adjusted date (SEBI rule: a postponed coupon never shifts later accruals).
All amounts are per 100 of ORIGINAL face.
"""
from __future__ import annotations

from datetime import date
from functools import lru_cache
from typing import NamedTuple

from ..dates.arith import add_months
from ..dates.calendar import get_calendar, verified_years
from ..daycount.conventions import DayCount, year_fraction
from ..errors import ScheduleError, ValidationError
from ..models.termsheet import StubType, TermSheet


class Period(NamedTuple):  # a NamedTuple: building one is ~4x cheaper than a frozen dataclass
    accrual_start: date
    accrual_end: date
    ref_start: date  # reference (quasi-coupon) period, used by ACT/ACT ICMA
    ref_end: date
    pay_date: date
    coupon: float  # per 100 original face
    principal: float  # per 100 original face repaid on pay_date
    outstanding: float  # per 100 original face outstanding during this accrual period


def _boundaries(ts: TermSheet) -> tuple[list[date], date]:
    """Unadjusted period boundaries [issue, c1, ..., maturity] and the quasi start before issue."""
    months = 12 // ts.frequency
    dates = [ts.maturity]
    k = 1
    while True:
        d = add_months(ts.maturity, -k * months, ts.eom)
        if d <= ts.issue_date:
            quasi_start = d
            break
        dates.append(d)
        k += 1
        if k > 12 * 100 + 5:
            raise ScheduleError("schedule exceeds the supported 100-year horizon")
    dates.append(ts.issue_date)
    dates.reverse()
    return dates, quasi_start


# A payment date is at most one calendar year after its (unadjusted) accrual end (the roll loop is
# bounded by 366 days), so a period that ended more than this long before settlement can never matter.
_SKIP_HORIZON_DAYS = 400


@lru_cache(maxsize=4096)
def generate_schedule(ts: TermSheet) -> tuple[Period, ...]:
    """The full schedule: every period with its coupon and adjusted payment date."""
    return _build(ts, None)


@lru_cache(maxsize=65536)
def schedule_for_settlement(ts: TermSheet, settlement: date) -> tuple[Period, ...]:
    """Same periods as ``generate_schedule``, but periods that ended long before ``settlement`` are
    inert placeholders (zero coupon, unadjusted pay date) because pricing never reads them. Used by
    the cash-flow compiler to avoid day-count and calendar work on history; identical in every
    field for periods that can reach a price (checked by tests/test_compile_lazy.py)."""
    return _build(ts, settlement)


def _build(ts: TermSheet, settlement: date | None) -> tuple[Period, ...]:
    bounds, quasi_start = _boundaries(ts)
    has_stub = quasi_start != ts.issue_date
    if has_stub and ts.stub is StubType.LONG_FIRST and len(bounds) > 2:
        if ts.day_count is DayCount.ACT_ACT_ICMA:
            raise ValidationError("LONG_FIRST stub is not supported with ACT_ACT_ICMA")
        del bounds[1]  # merge the stub into the next regular period
    cal = get_calendar(ts.calendar)
    amort = {step.date: step.fraction for step in (ts.amortization or ())}
    for d in amort:
        if d not in bounds:
            raise ValidationError(f"amortization date {d} is not a coupon date of the schedule")

    periods: list[Period] = []
    outstanding = 100.0
    n = len(bounds) - 1
    for i in range(n):
        start, end = bounds[i], bounds[i + 1]
        if i == 0 and has_stub:
            ref_start, ref_end = quasi_start, bounds[1]
            if ts.stub is StubType.LONG_FIRST and len(bounds) >= 2 and ref_end == end:
                ref_start, ref_end = start, end
        else:
            ref_start, ref_end = start, end
        is_last = i == n - 1
        principal = outstanding if is_last else 100.0 * amort.get(end, 0.0)
        if settlement is not None and (settlement - end).days > _SKIP_HORIZON_DAYS:
            periods.append(Period(start, end, ref_start, ref_end, end, 0.0, principal, outstanding))
        else:
            tau = year_fraction(ts.day_count, start, end, ref_start, ref_end, ts.frequency)
            coupon = outstanding * ts.coupon_rate * tau
            bdc = ts.effective_maturity_bdc if is_last else ts.bdc
            periods.append(
                Period(start, end, ref_start, ref_end, cal.adjust(end, bdc), coupon, principal, outstanding)
            )
        outstanding -= principal
    if outstanding > 1e-9 and periods[-1].principal != periods[-1].outstanding:
        raise ScheduleError("principal does not fully amortise")  # pragma: no cover
    # Payment dates must not go backwards after adjustment.
    for a, b in zip(periods, periods[1:]):
        if b.pay_date < a.pay_date:
            raise ScheduleError(f"payment dates out of order: {a.pay_date} then {b.pay_date}")
    return tuple(periods)


def _years(ys: list[int]) -> str:
    ys = sorted(ys)
    return ", ".join(map(str, ys)) if len(ys) <= 4 else f"{ys[0]}-{ys[-1]} ({len(ys)} years)"


def calendar_warnings(ts: TermSheet, settlement: date) -> tuple[str, ...]:
    """Visible notes when a price depends on holiday data that is not sourced for the years involved.

    Calendar IN carries verified holidays for some years only; elsewhere it falls back to weekends.
    Instead of doing that silently, every result whose remaining payment dates touch such a year says so.
    """
    known = verified_years(ts.calendar)
    if known is None:
        return ()
    years: set[int] = set()
    for p in generate_schedule(ts):
        if p.pay_date > settlement:
            years.update((p.accrual_end.year, p.pay_date.year))
    missing = sorted(y for y in years if y not in known)
    if not missing:
        return ()
    return (
        f"calendar {ts.calendar}: holidays are verified for {_years(list(known))} only; payment dates in "
        f"{_years(missing)} are adjusted for weekends only",
    )

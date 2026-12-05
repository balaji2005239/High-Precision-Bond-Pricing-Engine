"""Shared helpers and Hypothesis strategies."""
from __future__ import annotations

import os
from datetime import date, timedelta

import pytest
from hypothesis import settings
from hypothesis import strategies as st

from bondpx.dates.calendar import BDC, get_calendar
from bondpx.daycount import DayCount
from bondpx.models import TermSheet, parse_termsheet

# CI runs Hypothesis derandomized (same examples every run: a red build is never a fluke); locally the
# default profile keeps exploring new random examples. Set HYPOTHESIS_PROFILE=ci to reproduce CI exactly.
settings.register_profile("ci", derandomize=True, print_blob=True)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

QL_CONVENTIONS = [
    DayCount.THIRTY_360_US, DayCount.THIRTY_E_360, DayCount.ACT_360,
    DayCount.ACT_365F, DayCount.ACT_ACT_ISDA, DayCount.ACT_ACT_ICMA,
]
ALL_CONVENTIONS = [*QL_CONVENTIONS, DayCount.ACT_ACT_INDIA]


def make_ts(**kw) -> TermSheet:
    base = dict(
        id="T", issue_date="2022-03-15", maturity="2032-03-15", coupon_rate=0.07,
        frequency=2, day_count="ACT_ACT_ICMA", calendar="WEEKENDS", bdc="FOLLOWING",
    )
    base.update(kw)
    return parse_termsheet(base)


@st.composite
def term_sheets(draw, conventions=None, allow_eom=True, max_years=15):
    conventions = conventions or ALL_CONVENTIONS
    issue = date(2015, 1, 1) + timedelta(days=draw(st.integers(0, 365 * 12)))
    tenor_days = draw(st.integers(200, 365 * max_years))
    maturity = issue + timedelta(days=tenor_days)
    return make_ts(
        id="H",
        issue_date=issue.isoformat(),
        maturity=maturity.isoformat(),
        coupon_rate=draw(st.floats(0.0, 0.2, allow_nan=False)),
        frequency=draw(st.sampled_from([1, 2, 4, 12])),
        day_count=draw(st.sampled_from(conventions)).value,
        calendar=draw(st.sampled_from(["WEEKENDS", "NONE", "IN"])),
        bdc=draw(st.sampled_from([b.value for b in BDC])),
        eom=draw(st.booleans()) if allow_eom else False,
    )


@st.composite
def ts_with_settlement(draw, conventions=None, business_day=True, **kw):
    ts = draw(term_sheets(conventions=conventions, **kw))
    from bondpx.schedule import generate_schedule

    last = generate_schedule(ts)[-1].pay_date
    span = (last - ts.issue_date).days - 1
    s = ts.issue_date + timedelta(days=draw(st.integers(0, max(span, 0))))
    if business_day:
        s = get_calendar(ts.calendar).adjust(s, BDC.PRECEDING)
        if s < ts.issue_date:
            s = ts.issue_date
    return ts, s


@pytest.fixture
def ql():
    import QuantLib as ql_mod

    return ql_mod

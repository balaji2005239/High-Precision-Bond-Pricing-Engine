"""Day counts: hand-computed ISDA examples, SEBI leap-year rule, QuantLib parity, error paths."""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bondpx.daycount import DayCount, thirty_360_days, year_fraction
from bondpx.errors import ValidationError

D = date


@pytest.mark.parametrize(
    "d1,d2,expected",
    [
        (D(2007, 1, 15), D(2007, 1, 31), 16),  # D1=15 < 30, so D2=31 stays 31: 31-15 = 16
        (D(2007, 1, 31), D(2007, 2, 28), 28),  # D1=31 -> 30
        (D(2007, 2, 28), D(2007, 3, 31), 33),  # D1=28, D2=31 stays
        (D(2007, 1, 30), D(2007, 3, 31), 60),  # D1=30 and D2=31 -> D2=30
        (D(2007, 1, 31), D(2007, 3, 31), 60),  # D1=31->30, D2=31->30
    ],
)
def test_thirty_360_bond_basis_hand_cases(d1, d2, expected):
    assert thirty_360_days(d1, d2, european=False) == expected


@pytest.mark.parametrize(
    "d1,d2,expected",
    [(D(2007, 1, 15), D(2007, 1, 31), 15), (D(2007, 2, 28), D(2007, 3, 31), 32), (D(2007, 1, 31), D(2007, 3, 31), 60)],
)
def test_thirty_e_360_hand_cases(d1, d2, expected):
    assert thirty_360_days(d1, d2, european=True) == expected


def test_act_act_isda_textbook_example():
    # ISDA definitions example: 1 Nov 2003 -> 1 May 2004 = 61/365 + 121/366
    v = year_fraction(DayCount.ACT_ACT_ISDA, D(2003, 11, 1), D(2004, 5, 1))
    assert v == pytest.approx(61 / 365 + 121 / 366, abs=1e-15)
    assert v == pytest.approx(0.497724, abs=5e-7)


def test_act_360_and_365f():
    assert year_fraction(DayCount.ACT_360, D(2007, 12, 28), D(2008, 2, 28)) == pytest.approx(62 / 360)
    assert year_fraction(DayCount.ACT_365F, D(2007, 12, 28), D(2008, 2, 28)) == pytest.approx(62 / 365)


def test_icma_regular_and_stub_periods():
    f = lambda a, b, rs, re: year_fraction(DayCount.ACT_ACT_ICMA, a, b, rs, re, 2)  # noqa: E731
    assert f(D(2003, 11, 1), D(2004, 5, 1), D(2003, 11, 1), D(2004, 5, 1)) == pytest.approx(0.5)
    # short stub measured against the quasi-coupon period (Rule 251)
    assert f(D(2015, 2, 20), D(2015, 7, 20), D(2015, 1, 20), D(2015, 7, 20)) == pytest.approx(150 / (2 * 181))
    # additive across notional periods when a payment date is shifted past the reference end
    whole = f(D(2020, 1, 15), D(2020, 7, 17), D(2020, 1, 15), D(2020, 7, 15))
    assert whole == pytest.approx(0.5 + 2 / (2 * 184))


def test_india_leap_rule():
    f = lambda a, b: year_fraction(DayCount.ACT_ACT_INDIA, a, b)  # noqa: E731
    assert f(D(2015, 11, 13), D(2016, 11, 13)) == 1.0  # contains 29 Feb 2016: 366/366
    assert f(D(2016, 11, 13), D(2017, 11, 13)) == 1.0  # 365/365
    assert f(D(2016, 2, 29), D(2016, 3, 1)) == pytest.approx(1 / 366)  # 29 Feb is accrued
    assert f(D(2016, 3, 1), D(2016, 3, 2)) == pytest.approx(1 / 365)
    assert f(D(2015, 3, 1), D(2016, 2, 29)) == pytest.approx(365 / 365)  # [.., 29 Feb) excludes the 29th


def test_zero_length_and_errors():
    assert year_fraction(DayCount.ACT_365F, D(2020, 1, 1), D(2020, 1, 1)) == 0.0
    with pytest.raises(ValidationError):
        year_fraction(DayCount.ACT_360, D(2020, 1, 2), D(2020, 1, 1))
    with pytest.raises(ValidationError):
        year_fraction(DayCount.ACT_ACT_ICMA, D(2020, 1, 1), D(2020, 6, 1))  # needs a reference period


@settings(max_examples=300, deadline=None)
@given(st.dates(D(2000, 1, 1), D(2060, 12, 31)), st.integers(0, 365 * 12))
def test_fractions_are_nonnegative_and_additive_for_act_conventions(d1, delta):
    d2 = d1 + timedelta(days=delta)
    mid = d1 + timedelta(days=delta // 2)
    for dc in (DayCount.ACT_360, DayCount.ACT_365F):
        assert year_fraction(dc, d1, mid) + year_fraction(dc, mid, d2) == pytest.approx(year_fraction(dc, d1, d2), abs=1e-12)
    isda = year_fraction(DayCount.ACT_ACT_ISDA, d1, d2)
    assert isda >= 0.0
    assert year_fraction(DayCount.ACT_ACT_ISDA, d1, mid) + year_fraction(DayCount.ACT_ACT_ISDA, mid, d2) == pytest.approx(isda, abs=1e-12)


@pytest.mark.skipif(pytest.importorskip("QuantLib", reason="QuantLib missing") is None, reason="n/a")
@settings(max_examples=300, deadline=None)
@given(st.dates(D(2000, 1, 1), D(2050, 12, 31)), st.integers(1, 365 * 15))
def test_year_fractions_match_quantlib(d1, delta):
    import QuantLib as ql

    d2 = d1 + timedelta(days=delta)
    a, b = ql.Date(d1.day, d1.month, d1.year), ql.Date(d2.day, d2.month, d2.year)
    pairs = [
        (DayCount.ACT_360, ql.Actual360()),
        (DayCount.ACT_365F, ql.Actual365Fixed()),
        (DayCount.ACT_ACT_ISDA, ql.ActualActual(ql.ActualActual.ISDA)),
    ]
    if max(d1.day, d2.day) <= 30:
        pairs += [
            (DayCount.THIRTY_360_US, ql.Thirty360(ql.Thirty360.BondBasis)),
            (DayCount.THIRTY_E_360, ql.Thirty360(ql.Thirty360.European)),
        ]
    for ours, theirs in pairs:
        assert year_fraction(ours, d1, d2) == pytest.approx(theirs.yearFraction(a, b), abs=1e-12), (ours, d1, d2)

"""Invariant I12: parity with QuantLib (the industry-standard oracle).

Tolerances: price/accrued differences < 1e-8 per 100 face, yield difference < 1e-9.
ACT/ACT India (SEBI) has no QuantLib equivalent and is covered by the golden/hand tests.
"""
from __future__ import annotations

from datetime import date, timedelta

import pytest
from hypothesis import HealthCheck, assume, event, given, settings
from hypothesis import strategies as st

from bondpx.core import clean_from_yield, compile_cashflows, dirty_from_yield, ytm_from_dirty
from bondpx.dates.calendar import BDC, get_calendar
from bondpx.daycount import DayCount
from bondpx.errors import PricingError
from bondpx.schedule import generate_schedule

from .conftest import QL_CONVENTIONS, make_ts, ts_with_settlement

try:  # pragma: no cover
    import QuantLib as _ql
except ImportError:  # pragma: no cover
    _ql = None

pytestmark = pytest.mark.skipif(_ql is None, reason="QuantLib not installed")

FREQ = {1: "Annual", 2: "Semiannual", 4: "Quarterly", 12: "Monthly"}
BDC_MAP = {
    "UNADJUSTED": "Unadjusted", "FOLLOWING": "Following", "MODIFIED_FOLLOWING": "ModifiedFollowing",
    "PRECEDING": "Preceding", "MODIFIED_PRECEDING": "ModifiedPreceding",
}


def _ql_in_calendar():
    import json
    from importlib import resources

    cal = _ql.BespokeCalendar("IN")
    cal.addWeekend(_ql.Saturday)
    cal.addWeekend(_ql.Sunday)
    payload = json.loads(resources.files("bondpx.dates").joinpath("holidays_IN.json").read_text())
    for iso in payload["holidays"]:
        cal.addHoliday(_ql.Date(int(iso[8:10]), int(iso[5:7]), int(iso[:4])))
    return cal


def qdate(d: date):
    return _ql.Date(d.day, d.month, d.year)


def build_ql(ts):
    ql = _ql
    cal = {"WEEKENDS": ql.WeekendsOnly(), "NONE": ql.NullCalendar(), "IN": _ql_in_calendar()}[ts.calendar]
    freq = getattr(ql, FREQ[ts.frequency])
    sched = ql.Schedule(
        qdate(ts.issue_date), qdate(ts.maturity), ql.Period(freq), cal,
        ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, ts.eom,
    )
    dc = {
        DayCount.THIRTY_360_US: lambda: ql.Thirty360(ql.Thirty360.BondBasis),
        DayCount.THIRTY_E_360: lambda: ql.Thirty360(ql.Thirty360.European),
        DayCount.ACT_360: lambda: ql.Actual360(),
        DayCount.ACT_365F: lambda: ql.Actual365Fixed(),
        DayCount.ACT_ACT_ISDA: lambda: ql.ActualActual(ql.ActualActual.ISDA),
        DayCount.ACT_ACT_ICMA: lambda: ql.ActualActual(ql.ActualActual.ISMA, sched),
    }[ts.day_count]()
    pay_bdc = getattr(ql, BDC_MAP[ts.bdc.value])
    if ts.record_date_days is None:
        bond = ql.FixedRateBond(0, 100.0, sched, [ts.coupon_rate], dc, pay_bdc, 100.0, qdate(ts.issue_date), cal)
    else:  # ex-coupon: QuantLib's own option, N calendar days before the (adjusted) payment date
        bond = ql.FixedRateBond(0, 100.0, sched, [ts.coupon_rate], dc, pay_bdc, 100.0, qdate(ts.issue_date), cal,
                                ql.Period(ts.record_date_days, ql.Days), ql.NullCalendar(), ql.Unadjusted, False)
    return bond, dc, freq


def ql_prices(ts, settle: date, y: float):
    ql = _ql
    bond, dc, freq = build_ql(ts)
    ql.Settings.instance().evaluationDate = qdate(settle)
    sd = qdate(settle)
    clean = bond.cleanPrice(y, dc, ql.Compounded, freq, sd)
    accrued = bond.accruedAmount(sd)
    return clean, accrued, bond, dc, freq, sd


@pytest.mark.parametrize("dc", QL_CONVENTIONS)
def test_regular_bond_matches_quantlib(dc):
    ts = make_ts(day_count=dc.value)
    for settle in (date(2026, 12, 7), date(2026, 3, 16), date(2030, 9, 14)):
        b = compile_cashflows(ts, settle, basis="payment")
        clean_ql, acc_ql, *_ = ql_prices(ts, settle, 0.0812)
        assert b.accrued == pytest.approx(acc_ql, abs=1e-8)
        assert clean_from_yield(b, 0.0812) == pytest.approx(clean_ql, abs=1e-8)


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
@given(ts_with_settlement(conventions=QL_CONVENTIONS))
def test_random_bonds_match_quantlib(case):
    _check_parity(*case)


def _icma_stub_reference_differs(ts, periods) -> bool:
    p0 = periods[0]
    if len(periods) == 1:
        return True
    if p0.ref_start == p0.accrual_start:  # first period is regular
        return False
    ql_start = qdate(p0.ref_end) - _ql.Period(12 // ts.frequency, _ql.Months)
    if ts.eom and _ql.Date.isEndOfMonth(qdate(p0.ref_end)):
        # QuantLib applies its EOM rule from the first coupon date even when maturity is not a month end.
        ql_start = _ql.Date.endOfMonth(ql_start)
    return ql_start != qdate(p0.ref_start)


def _assert_icma_matches_quantlib_formula(ts, settle, periods):
    plain = _ql.ActualActual(_ql.ActualActual.ISMA)  # Rule 251 on the reference period passed in
    pj = next(p for p in periods if p.accrual_start <= settle < p.accrual_end) if settle < periods[-1].accrual_end else None
    assume(pj is not None and pj.pay_date > settle)
    b = compile_cashflows(ts, settle, basis="payment")
    rd = ts.record_date_days
    if rd is not None and settle >= pj.pay_date - timedelta(days=rd):  # ex-coupon: negative accrued
        want = -100 * ts.coupon_rate * plain.yearFraction(qdate(settle), qdate(pj.accrual_end), qdate(pj.ref_start), qdate(pj.ref_end))
    else:
        want = 100 * ts.coupon_rate * plain.yearFraction(qdate(pj.accrual_start), qdate(settle), qdate(pj.ref_start), qdate(pj.ref_end))
    assert b.accrued == pytest.approx(want, abs=1e-10), f"{ts!r} settle={settle}"


def _check_parity(ts, settle):
    # Verified difference: with the EOM flag, QuantLib treats the last BUSINESS day as month end (maturity
    # Fri 29 Apr 2016, 30 Apr a Saturday: QuantLib rolls the schedule to 30 Oct 2015, we keep 29 Oct);
    # ours is the ISDA calendar-day rule. They coincide on a calendar with no closed days.
    assume(not (ts.eom and ts.calendar != "NONE"))
    # (A former exclusion here dropped every 30/360 bond touching the 31st, justified by a false claim
    # about QuantLib's day count. It hid a real bug in the first discount exponent; see SUBMISSION.md section 8.
    # 30/360 bonds are now compared on every date.)
    periods = generate_schedule(ts)
    if settle >= periods[-1].pay_date:
        return
    if ts.day_count is DayCount.ACT_ACT_ICMA and _icma_stub_reference_differs(ts, periods):
        # Checked difference (not skipped blindly): for a first STUB period QuantLib's bond picks its
        # quasi-coupon start as "first coupon minus one tenor" (30 Jun - 6m = 30 Dec), or, for a
        # one-period bond, its schedule-based counter ignores the reference period. We take the date
        # the bond would have paid on, anchored on the maturity day (31 Dec), per ICMA Rule 251.
        # Proof that only the reference period differs: QuantLib's own ISMA formula, given OUR
        # reference period, must reproduce our accrued exactly.
        _assert_icma_matches_quantlib_formula(ts, settle, periods)
        return
    y = 0.0731
    b = compile_cashflows(ts, settle, basis="payment")
    try:
        clean_ql, acc_ql, bond, dc, freq, sd = ql_prices(ts, settle, y)
    except RuntimeError as exc:
        # QuantLib's schedule-bound ISMA counter cannot measure a maturity payment that an
        # adjustment pushes past the unadjusted schedule end: it is not an oracle there.
        assume("out of range of schedule" not in str(exc))
        raise
    ctx = f"{ts!r} settle={settle}"
    assert b.accrued == pytest.approx(acc_ql, abs=1e-8), ctx
    assert clean_from_yield(b, y) == pytest.approx(clean_ql, abs=1e-8), ctx
    if not (b.exponents > 0).any():
        # Every remaining flow has zero discount time (e.g. 30/360 zero coupon settling 30 Oct, period
        # ending 31 Oct: 31st clamps to 30, so 0 days remain). The price is yield-independent: no yield
        # exists. QuantLib's solver either fails to bracket or returns an arbitrary yield (any yield
        # reproduces the price); ours must refuse with a typed error rather than return a number.
        with pytest.raises(PricingError):
            ytm_from_dirty(b, dirty_from_yield(b, y))
        return
    # yield round trip against QuantLib's own solver
    y_ql = bond.bondYield(_ql.BondPrice(clean_ql, _ql.BondPrice.Clean), dc, _ql.Compounded, freq, sd, 1e-13, 200)
    assert ytm_from_dirty(b, dirty_from_yield(b, y)) == pytest.approx(y, abs=1e-10)
    assert y_ql == pytest.approx(y, abs=1e-8)


def test_cashflow_amounts_and_dates_match_quantlib():
    ts = make_ts(issue_date="2023-02-28", maturity="2031-08-31", eom=True, day_count="THIRTY_360_US", frequency=2)
    bond, *_ = build_ql(ts)
    ours = generate_schedule(ts)
    theirs = [cf for cf in bond.cashflows() if cf.date() > qdate(ts.issue_date)]
    assert len(ours) >= 1 and len(theirs) >= len(ours)
    for p, cf in zip(ours, theirs):
        assert qdate(p.pay_date) == cf.date()
        assert p.coupon == pytest.approx(cf.amount(), abs=1e-8)


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
@given(ts_with_settlement(conventions=QL_CONVENTIONS), st.integers(1, 31), st.floats(0.0, 1.2), st.sampled_from([1, 2, 4, 12]))
def test_ex_coupon_bonds_match_quantlib_ex_coupon_option(case, record_days, frac, freq):
    """Record-date pricing (removed payments, negative accrued) against QuantLib's exCouponPeriod.

    Settlement is placed ``frac x record_days`` days before a payment, so most cases fall inside the
    window (frac < 1) and some just outside it (frac > 1). Monthly bonds are included: with a window longer
    than a short period, two payments can be ex at once (a real bug this test found).
    """
    ts, settle = case
    ts = ts.model_copy(update={"record_date_days": record_days, "frequency": freq})
    periods = generate_schedule(ts)
    future = [p for p in periods if p.pay_date > settle]
    assume(future)
    # Business-day settlement, as in the main parity test: a non-business day inside a holiday gap
    # (coupon date on a weekend, paid Monday) books the due coupon differently (documented).
    settle = get_calendar(ts.calendar).adjust(future[0].pay_date - timedelta(days=round(frac * record_days)), BDC.PRECEDING)
    assume(settle >= ts.issue_date)

    def ex(p):
        return settle < p.pay_date and settle >= p.pay_date - timedelta(days=record_days)

    # Every remaining payment ex: refused by design (nothing left to buy).
    assume(not all(ex(p) for p in periods if p.pay_date > settle))
    # Documented difference: settling exactly on the first day of a period whose payment is already
    # ex. QuantLib's coupon returns 0 accrued for d <= accrual start before it looks at ex-coupon, so
    # its clean price jumps by a full coupon for that one day; we return minus the full coupon, which
    # keeps the clean price continuous (tests/test_ex_coupon.py pins this).
    assume(not any(p.accrual_start == settle and ex(p) for p in periods))
    n_ex = sum(1 for p in periods if ex(p))
    event(f"ex payments at settlement: {min(n_ex, 2)}")
    _check_parity(ts, settle)


@pytest.mark.parametrize("settle", [date(2026, 2, 24), date(2026, 2, 25), date(2026, 2, 26), date(2026, 2, 27)])
def test_two_payments_ex_at_once_matches_quantlib(settle):
    """Coupons on the 28th, 31-day window: from 25 Feb both the 28 Feb and 28 Mar coupons are ex."""
    ts = make_ts(issue_date="2025-01-28", maturity="2027-03-28", coupon_rate=0.12, frequency=12,
                 day_count="ACT_365F", calendar="NONE", bdc="UNADJUSTED", record_date_days=31)
    b = compile_cashflows(ts, settle, basis="payment")
    clean_ql, acc_ql, *_ = ql_prices(ts, settle, 0.07)
    assert b.accrued == pytest.approx(acc_ql, abs=1e-10)
    assert clean_from_yield(b, 0.07) == pytest.approx(clean_ql, abs=1e-10)


@pytest.mark.parametrize("dc", ["THIRTY_360_US", "THIRTY_E_360"])
@pytest.mark.parametrize("settle", [date(2024, 12, 4), date(2024, 12, 31), date(2025, 1, 30), date(2024, 2, 29)])
def test_30_360_month_end_bond_matches_quantlib(dc, settle):
    """Regression for SUBMISSION.md section 8: maturity on the 31st. The first discount period must be
    'period days minus days already accrued' (QuantLib, Excel DSC = E - A), not days(settle, coupon)."""
    ts = make_ts(issue_date="2018-07-10", maturity="2025-07-31", day_count=dc, calendar="NONE", bdc="UNADJUSTED",
                 frequency=2, coupon_rate=0.07)
    for basis in ("payment", "scheduled"):
        b = compile_cashflows(ts, settle, basis=basis)
        clean_ql, acc_ql, *_ = ql_prices(ts, settle, 0.0731)
        assert b.accrued == pytest.approx(acc_ql, abs=1e-10)
        assert clean_from_yield(b, 0.0731) == pytest.approx(clean_ql, abs=1e-10), basis


@settings(max_examples=400, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
@given(ts_with_settlement(conventions=QL_CONVENTIONS, business_day=False))
def test_any_day_settlement_matches_quantlib(case):
    """Settlement on ANY calendar day, weekends and holiday gaps included (second review: the earlier
    strategy only settled on business days, so payment gaps were never compared)."""
    _check_parity(*case)

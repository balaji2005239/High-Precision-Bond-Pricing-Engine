"""Edge conditions named in SUBMISSION.md section 5."""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from bondpx.core import (
    ZeroCurve,
    compile_cashflows,
    dirty_from_yield,
    price_on_curve,
    risk_measures,
    ytm_from_dirty,
    z_spread,
)
from bondpx.errors import PricingError, ValidationError
from bondpx.schedule import generate_schedule

from .conftest import make_ts


def test_settlement_on_coupon_date_has_zero_accrued_and_excludes_that_coupon():
    ts = make_ts(calendar="NONE")
    b = compile_cashflows(ts, date(2026, 3, 15))
    assert b.accrued == 0.0
    assert b.pay_dates[0] == date(2026, 9, 15)  # the 15 Mar coupon is paid to the seller
    assert dirty_from_yield(b, 0.07) == pytest.approx(100.0, abs=1e-9)


def test_settlement_day_before_maturity_prices_close_to_redemption_plus_accrual():
    ts = make_ts(calendar="NONE")
    b = compile_cashflows(ts, date(2032, 3, 14))
    assert len(b.cf) == 1 and b.cf[0] == pytest.approx(103.5)
    assert dirty_from_yield(b, 0.07) == pytest.approx(103.5 * (1.035) ** -b.exponents[0])


@pytest.mark.parametrize("settle", [date(2032, 3, 15), date(2032, 3, 16)])
def test_settlement_at_or_after_maturity_is_rejected(settle):
    with pytest.raises(ValidationError):
        compile_cashflows(make_ts(calendar="NONE"), settle)


def test_settlement_before_issue_is_rejected():
    with pytest.raises(ValidationError):
        compile_cashflows(make_ts(), date(2022, 3, 14))


def test_leap_day_as_issue_settlement_and_maturity():
    ts = make_ts(issue_date="2020-02-29", maturity="2024-02-29", frequency=1, calendar="NONE", day_count="ACT_ACT_INDIA")
    for s in (date(2020, 2, 29), date(2021, 2, 28), date(2024, 2, 28)):
        b = compile_cashflows(ts, s)
        assert 0.0 <= b.accrued <= 7.0 + 1e-12
        assert ytm_from_dirty(b, dirty_from_yield(b, 0.065)) == pytest.approx(0.065, abs=1e-10)


def test_zero_coupon_bond_prices_by_pure_discounting():
    ts = make_ts(coupon_rate=0.0, issue_date="2024-01-15", maturity="2029-01-15", calendar="NONE")
    b = compile_cashflows(ts, date(2024, 1, 15))
    assert b.accrued == 0.0
    assert dirty_from_yield(b, 0.06) == pytest.approx(100.0 / 1.03**10, rel=1e-12)


def test_tiny_coupon_and_very_long_bond_solve():
    tiny = make_ts(coupon_rate=1e-6)
    assert ytm_from_dirty(compile_cashflows(tiny, date(2026, 12, 7)), 60.0) > 0
    century = make_ts(issue_date="2020-01-15", maturity="2120-01-15", frequency=2, calendar="NONE", coupon_rate=0.05)
    b = compile_cashflows(century, date(2026, 12, 7))
    assert len(b.cf) == 187  # Jan/Jul coupons from Jan 2027 to Jan 2120
    assert ytm_from_dirty(b, dirty_from_yield(b, 0.05)) == pytest.approx(0.05, abs=1e-10)


def test_negative_yield_and_extreme_yield():
    b = compile_cashflows(make_ts(calendar="NONE"), date(2026, 12, 7))
    assert dirty_from_yield(b, -0.02) > dirty_from_yield(b, 0.0) > dirty_from_yield(b, 0.5)
    assert ytm_from_dirty(b, dirty_from_yield(b, -0.02)) == pytest.approx(-0.02, abs=1e-10)
    assert ytm_from_dirty(b, dirty_from_yield(b, 2.0)) == pytest.approx(2.0, abs=1e-9)  # 200 % yield
    with pytest.raises(ValidationError):
        dirty_from_yield(b, -2.0)  # at the compounding limit -f


def test_deep_discount_and_premium_prices_solve():
    b = compile_cashflows(make_ts(calendar="NONE"), date(2026, 12, 7))
    for price in (0.01, 1.0, 40.0, 250.0, 1000.0):
        y = ytm_from_dirty(b, price)
        assert dirty_from_yield(b, y) == pytest.approx(price, rel=1e-10)


@pytest.mark.parametrize("bad", [0.0, -5.0, float("nan"), float("inf")])
def test_non_positive_or_non_finite_prices_raise_typed_errors(bad):
    b = compile_cashflows(make_ts(calendar="NONE"), date(2026, 12, 7))
    with pytest.raises(PricingError):
        ytm_from_dirty(b, bad)


def test_single_stub_period_follows_icma_rule_251():
    # Whole life is one 200-day period against a 365-day quasi-coupon period. QuantLib's ISMA
    # uses a different heuristic here; we follow Rule 251 (day count / (freq * reference days)).
    ts = make_ts(issue_date="2015-01-01", maturity="2015-07-20", frequency=1, coupon_rate=0.125, calendar="NONE")
    p = generate_schedule(ts)[0]
    assert p.coupon == pytest.approx(100 * 0.125 * 200 / 365)


def test_amortising_bond_prices_per_100_outstanding():
    amort = make_ts(
        issue_date="2020-01-15", maturity="2024-01-15", frequency=1, calendar="NONE",
        amortization=[{"date": "2022-01-15", "fraction": 0.5}],
    )
    b = compile_cashflows(amort, date(2022, 6, 15))
    assert b.outstanding == 50.0
    assert b.cf[-1] == pytest.approx(100.0 + 7.0)  # per 100 OUTSTANDING: redemption + one coupon
    # After the repayment it must price exactly like a fresh bond on the remaining principal.
    fresh = make_ts(issue_date="2022-01-15", maturity="2024-01-15", frequency=1, calendar="NONE")
    f = compile_cashflows(fresh, date(2022, 6, 15))
    assert dirty_from_yield(b, 0.07) == pytest.approx(dirty_from_yield(f, 0.07), abs=1e-12)
    assert b.accrued == pytest.approx(f.accrued, abs=1e-12)


def test_payment_in_holiday_gap_is_a_future_flow_with_zero_exponent():
    # 13 Nov 2016 (Sunday) coupon is paid Monday 14 Nov; settling on the Sunday leaves it pending.
    ts = make_ts(issue_date="2013-11-13", maturity="2018-11-13", frequency=1, coupon_rate=0.0895,
                 day_count="ACT_ACT_INDIA", calendar="WEEKENDS", bdc="FOLLOWING")
    b = compile_cashflows(ts, date(2016, 11, 13))
    assert b.pay_dates[0] == date(2016, 11, 14) and b.exponents[0] == 0.0
    # The due coupon is the accrued (else clean price would jump by 8.95 for one day); settlement is
    # the first day of the new period, so nothing has accrued in it yet.
    assert b.accrued == pytest.approx(8.95)


def test_clean_price_is_continuous_across_a_weekend_payment_gap():
    """Second independent review: coupon date Saturday 28 Feb 2026, paid Monday. Settling on the
    weekend used to move the clean price by a whole coupon (accrued 0 while the coupon was still in the
    dirty price). Scheduled basis: continuous. Payment basis: equals QuantLib (see the parity tests)."""
    from bondpx.engines import price_bond
    from bondpx.models import Quote

    ts = make_ts(issue_date="2024-08-31", maturity="2029-08-31", coupon_rate=0.08, frequency=2,
                 day_count="THIRTY_360_US", calendar="WEEKENDS", bdc="FOLLOWING")
    days = [date(2026, 2, 27), date(2026, 2, 28), date(2026, 3, 1), date(2026, 3, 2)]
    cleans = [price_bond(ts, d, Quote(type="yield", value=0.08)).clean for d in days]
    assert max(cleans) - min(cleans) < 0.01, cleans


def test_scheduled_and_payment_basis_differ_only_when_a_payment_shifts():
    plain = make_ts(calendar="NONE")
    # Same quantity by two formulas (ICMA year fractions vs positions on the bond's schedule, independent review):
    # equal up to float rounding (about 6e-16), so compared to 1e-14, not bit for bit.
    np.testing.assert_allclose(compile_cashflows(plain, date(2026, 12, 7)).exponents,
                               compile_cashflows(plain, date(2026, 12, 7), basis="payment").exponents, rtol=1e-14)
    shifted = make_ts(calendar="WEEKENDS", bdc="FOLLOWING")
    s = date(2026, 12, 7)
    ps = dirty_from_yield(compile_cashflows(shifted, s), 0.0812)
    pp = dirty_from_yield(compile_cashflows(shifted, s, basis="payment"), 0.0812)
    assert abs(ps - pp) < 0.01  # a weekend shift moves the price by well under a cent per 100


def test_z_spread_round_trip_and_flat_curve():
    b = compile_cashflows(make_ts(calendar="NONE"), date(2026, 12, 7))
    curve = ZeroCurve((0.25, 1, 3, 5, 10), (0.062, 0.066, 0.070, 0.0725, 0.075))
    for s in (-0.01, 0.0, 0.0125, 0.08):
        assert z_spread(b, curve, price_on_curve(b, curve, s)) == pytest.approx(s, abs=1e-10)
    assert price_on_curve(b, curve, 0.0) > price_on_curve(b, curve, 0.01)


def test_risk_signs():
    b = compile_cashflows(make_ts(calendar="NONE"), date(2026, 12, 7))
    r = risk_measures(b, 0.08)
    assert r.macaulay_duration > r.modified_duration > 0 and r.convexity > 0 and r.dv01 > 0 and r.yield_elasticity < 0


def test_yield_is_undefined_when_every_remaining_flow_has_zero_exponent():
    # Maturity Saturday 23 Dec 2017, paid Monday 25 Dec (FOLLOWING). Settling on Sunday 24 Dec, the
    # final flow is due but unpaid: zero discount time, so the price is the same at EVERY yield and no
    # yield can be recovered. The engine must refuse, not guess.
    ts = make_ts(issue_date="2017-06-23", maturity="2017-12-23", coupon_rate=0.0, frequency=2,
                 day_count="THIRTY_360_US", calendar="WEEKENDS", bdc="FOLLOWING")
    b = compile_cashflows(ts, date(2017, 12, 24))
    assert b.exponents.tolist() == [0.0]
    assert dirty_from_yield(b, 0.0) == dirty_from_yield(b, 0.9) == pytest.approx(100.0)
    with pytest.raises(PricingError, match="minimum attainable price"):
        ytm_from_dirty(b, 100.0)


def test_30_360_one_day_before_maturity_on_the_31st_is_one_day_of_discounting():
    # Period 1 Jan -> 31 Dec, settle 30 Dec: 30/360 counts 30 Dec -> 31 Dec as 0 days, but the market
    # convention (QuantLib's stepwise time, Excel DSC = E - A) discounts over period days minus accrued days:
    # 360 - 359 = 1 day. The old direct count (0 days) was SUBMISSION.md section 8.
    ts = make_ts(issue_date="2016-01-01", maturity="2016-12-31", coupon_rate=0.0, frequency=1,
                 day_count="THIRTY_360_US", calendar="NONE")
    assert compile_cashflows(ts, date(2016, 12, 30)).exponents.tolist() == pytest.approx([1 / 360])


def test_one_day_zero_coupon_extreme_price_is_solved_or_refused_never_wrong():
    ts = make_ts(issue_date="2015-01-01", maturity="2015-08-11", coupon_rate=0.0, frequency=1,
                 day_count="THIRTY_360_US", calendar="NONE")
    b = compile_cashflows(ts, date(2015, 8, 10))
    y = ytm_from_dirty(b, 106.0)  # needs 1 + y within ~1e-9 of the compounding limit
    assert dirty_from_yield(b, y) == pytest.approx(106.0, rel=1e-7)
    with pytest.raises(PricingError):
        ytm_from_dirty(b, 1.0e9)  # beyond double precision at the compounding limit


def test_regression_long_monthly_bond_converges_from_steep_side():
    # Found by the 100k-bond benchmark: Newton on the PRICE needed >200 steps for a 15y monthly bond
    # (137 flows) because the first step overshot to y=-6 where the price is 1e43. Newton on ln(price)
    # converges in a handful of steps. Guard the behaviour, not just the result.
    ts = make_ts(issue_date="2023-04-19", maturity="2038-04-08", coupon_rate=0.0525, frequency=12,
                 day_count="ACT_ACT_ISDA")
    b = compile_cashflows(ts, date(2026, 12, 7))
    assert len(b.cf) > 130
    for price in (30.0, 82.3802560270592, 150.0, 400.0):
        y = ytm_from_dirty(b, price)
        assert dirty_from_yield(b, y) == pytest.approx(price, rel=1e-9)


def test_india_calendar_shifts_a_coupon_on_a_published_holiday():
    from bondpx.dates.calendar import BDC, get_calendar

    cal = get_calendar("IN")
    assert cal.adjust(date(2026, 3, 3), BDC.FOLLOWING) == date(2026, 3, 4)  # Holi
    assert cal.adjust(date(2026, 3, 3), BDC.PRECEDING) == date(2026, 3, 2)
    assert cal.adjust(date(2026, 12, 25), BDC.FOLLOWING) == date(2026, 12, 28)  # Fri -> Mon
    assert cal.adjust(date(2026, 3, 4), BDC.FOLLOWING) == date(2026, 3, 4)
    # unpopulated years fall back to weekends only (documented)
    assert cal.adjust(date(2027, 1, 26), BDC.FOLLOWING) == date(2027, 1, 26)


def test_coupon_paid_before_period_end_accrues_nothing():
    # PRECEDING: the 9 Jan coupon (a Saturday in 2016) is paid Fri 8 Jan. Settling ON 8 Jan the seller has
    # received the whole period; accrued must be 0 (QuantLib agrees) - found by the parity property test.
    ts = make_ts(issue_date="2015-01-02", maturity="2016-04-09", coupon_rate=0.125, frequency=4,
                 day_count="THIRTY_360_US", calendar="WEEKENDS", bdc="PRECEDING")
    b = compile_cashflows(ts, date(2016, 1, 8))
    assert b.accrued == 0.0
    assert b.pay_dates[0] > date(2016, 1, 8)


def test_settlement_after_weekend_maturity_before_rolled_payment():
    """Maturity on a Saturday is paid Monday (FOLLOWING). Settling on the Saturday/Sunday used to crash
    with a bare StopIteration (found by Hypothesis); the last period is fully accrued and unpaid."""
    from datetime import date

    from bondpx.core import compile_cashflows

    ts = make_ts(issue_date="2017-06-23", maturity="2017-12-23", coupon_rate=0.08, frequency=2,
                 day_count="THIRTY_360_US", calendar="WEEKENDS", bdc="FOLLOWING")
    for s in (date(2017, 12, 23), date(2017, 12, 24)):
        b = compile_cashflows(ts, s)
        assert b.accrued == pytest.approx(4.0) and b.pay_dates == (date(2017, 12, 25),)
        assert b.exponents[0] == 0.0 and b.cf[0] == pytest.approx(104.0)

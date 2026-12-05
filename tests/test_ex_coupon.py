"""Record-date (ex-coupon) handling: opt-in via ``record_date_days``; off by default."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from bondpx.core import compile_cashflows
from bondpx.core.vcompile import compile_batch
from bondpx.engines import price_bond
from bondpx.errors import ValidationError
from bondpx.models import Quote, parse_termsheet

BASE = {"id": "EX", "issue_date": "2024-01-15", "maturity": "2029-01-15", "coupon_rate": 0.08, "frequency": 2,
        "day_count": "THIRTY_360_US", "calendar": "NONE", "bdc": "UNADJUSTED"}


def _ts(**kw):
    return parse_termsheet({**BASE, **kw})


def _price(ts, s, y=0.07):
    return price_bond(ts, s, Quote(type="yield", value=y))


def test_off_by_default_is_unchanged():
    s = date(2026, 7, 10)  # five days before a coupon
    a, b = _price(_ts(), s), _price(_ts(record_date_days=None), s)
    assert a.clean == b.clean and a.accrued > 0


def test_before_record_date_nothing_changes():
    s = date(2026, 6, 29)  # 16 days before 15 Jul; the record date is 30 Jun
    a, b = _price(_ts(), s), _price(_ts(record_date_days=15), s)
    assert a.dirty == b.dirty and a.accrued == b.accrued


def test_ex_period_drops_the_coupon_and_accrued_goes_negative():
    s = date(2026, 7, 5)  # 10 days before the 15 Jul coupon, inside the 15-day window
    plain, ex = _price(_ts(), s), _price(_ts(record_date_days=15), s)
    assert ex.accrued == pytest.approx(-4.0 * 10 / 180, rel=1e-12)  # 10 days of a 4.00 coupon, 30/360
    assert ex.dirty < plain.dirty - 3.0  # the 4.00 coupon is gone (less its small discounting)
    blk = compile_cashflows(_ts(record_date_days=15), s)
    assert blk.pay_dates[0] == date(2027, 1, 15)


def test_clean_price_is_continuous_across_the_record_date():
    ts = _ts(record_date_days=15)
    before = _price(ts, date(2026, 6, 29)).clean
    on = _price(ts, date(2026, 6, 30)).clean  # first ex day
    assert abs(on - before) < 0.05  # dirty drops by ~4, accrued drops by ~4: clean barely moves


def test_final_payment_window_is_a_typed_error():
    with pytest.raises(ValidationError, match="record-date window"):
        compile_cashflows(_ts(record_date_days=15), date(2029, 1, 5))


def test_yield_round_trip_in_ex_period():
    ts = _ts(record_date_days=15)
    from bondpx.engines import price_bond as pb
    r = pb(ts, date(2026, 7, 5), Quote(type="yield", value=0.0833))
    back = pb(ts, date(2026, 7, 5), Quote(type="clean_price", value=r.clean))
    assert back.ytm == pytest.approx(0.0833, abs=1e-9)


def test_batch_routes_ex_coupon_bonds_through_the_reference_compiler():
    ts = _ts(record_date_days=15)
    s = date(2026, 7, 5)
    b = compile_batch([ts, _ts(id="PLAIN")], s, "payment")
    assert b.fallback == 1 and b.fast == 1
    want = compile_cashflows(ts, s, "payment")
    assert np.allclose(b.cf[0, : len(want.cf)], want.cf) and b.accrued[0] == pytest.approx(want.accrued)
    assert timedelta(days=15).days == 15


def test_two_payments_can_be_ex_at_once_with_a_long_window():
    """Coupons on the 28th, 28-day February period, 31-day window: on 25-27 Feb both the 28 Feb and
    the 28 Mar coupons have passed their record dates (QuantLib agrees; this was a bug)."""
    ts = _ts(issue_date="2025-01-28", maturity="2027-03-28", coupon_rate=0.12, frequency=12,
             day_count="ACT_365F", record_date_days=31)
    blk = compile_cashflows(ts, date(2026, 2, 26))
    assert blk.pay_dates[0] == date(2026, 4, 28)
    assert blk.accrued < 0  # only the current period's days are owed back, as in QuantLib


def test_clean_price_continuous_when_window_covers_a_whole_period():
    """Settling on the first day of a period whose payment is already ex: accrued is minus the full
    coupon, so clean price does not jump (QuantLib returns 0 accrued on that one day; documented)."""
    ts = _ts(issue_date="2025-01-31", maturity="2027-03-31", coupon_rate=0.12, frequency=12,
             day_count="ACT_365F", record_date_days=31)
    cleans = [_price(ts, d).clean for d in (date(2026, 2, 27), date(2026, 2, 28), date(2026, 3, 1))]
    assert max(cleans) - min(cleans) < 0.05
    assert compile_cashflows(ts, date(2026, 2, 28)).accrued == pytest.approx(-100 * 0.12 * 31 / 365)

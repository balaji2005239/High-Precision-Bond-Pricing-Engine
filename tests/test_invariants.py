"""Core invariants I1-I10 (property-based). Each test names the invariant it proves."""
from __future__ import annotations

import math
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from bondpx.core import (
    clean_from_yield,
    compile_cashflows,
    dirty_from_yield,
    risk_measures,
    ytm_from_dirty,
)
from bondpx.daycount import DayCount
from bondpx.errors import BondPXError
from bondpx.schedule import generate_schedule

from .conftest import make_ts, ts_with_settlement

SET = settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
YIELDS = st.floats(-0.04, 0.40, allow_nan=False)


def _block(ts, settle, yield_sensitive=False):
    assume(settle < generate_schedule(ts)[-1].pay_date)
    b = compile_cashflows(ts, settle)
    if yield_sensitive:
        # Under 30/360 a 1-day interval can be 0 days, leaving only exponent-0 flows: the price is
        # then yield-independent and no yield exists (see test_edge_cases: typed PricingError).
        assume(bool((b.exponents > 0).any()))
    return b


@SET
@given(ts_with_settlement(), YIELDS)
def test_I1_dirty_equals_clean_plus_accrued(case, y):
    b = _block(*case)
    assert dirty_from_yield(b, y) == pytest.approx(clean_from_yield(b, y) + b.accrued, abs=1e-12)


@SET
@given(ts_with_settlement(), st.floats(-0.03, 0.35, allow_nan=False))
def test_I2_price_yield_round_trip(case, y):
    b = _block(*case, yield_sensitive=True)
    d = dirty_from_yield(b, y)
    assume(d > 1e-6)  # prices that small are beyond double-precision resolution of the yield
    assert ytm_from_dirty(b, d) == pytest.approx(y, abs=1e-9)


@SET
@given(ts_with_settlement(), YIELDS, YIELDS)
def test_I3_price_strictly_decreasing_and_convex_in_yield(case, y1, y2):
    b = _block(*case, yield_sensitive=True)
    assume(abs(y1 - y2) > 1e-6)
    lo, hi = sorted((y1, y2))
    p_lo, p_hi, p_mid = (dirty_from_yield(b, v) for v in (lo, hi, 0.5 * (lo + hi)))
    assert p_lo > p_hi
    assert p_mid <= 0.5 * (p_lo + p_hi) + 1e-9 * p_lo


@SET
@given(ts_with_settlement())
def test_I4_accrued_bounds(case):
    ts, settle = case
    b = _block(ts, settle)
    periods = generate_schedule(ts)
    pj = next(p for p in periods if p.accrual_start <= settle < p.accrual_end)
    period_coupon = pj.coupon / (pj.outstanding / 100.0)
    assert -1e-12 <= b.accrued <= period_coupon + 1e-12
    if settle == pj.accrual_start:
        assert b.accrued == 0.0


@SET
@given(st.floats(0.0, 0.2, allow_nan=False), st.sampled_from([1, 2, 4]), st.integers(2, 25), st.integers(0, 40))
def test_I8_par_bond_prices_at_par_on_coupon_dates(coupon, freq, years, k):
    ts = make_ts(coupon_rate=coupon, frequency=freq, maturity=f"{2022 + years}-03-15", issue_date="2022-03-15", calendar="NONE")
    periods = generate_schedule(ts)
    p = periods[k % len(periods)]
    assume(p.accrual_start < ts.maturity)
    b = compile_cashflows(ts, p.accrual_start)
    assert b.accrued == 0.0
    assert dirty_from_yield(b, coupon) == pytest.approx(100.0, abs=1e-9)


@SET
@given(ts_with_settlement(), st.floats(0.005, 0.25, allow_nan=False))
def test_I9_analytic_risk_matches_finite_differences(case, y):
    b = _block(*case)
    assume(b.cf.size > 0)
    h = 1e-4  # large enough that second-difference rounding noise stays below the tolerance
    p0, up, dn = dirty_from_yield(b, y), dirty_from_yield(b, y + h), dirty_from_yield(b, y - h)
    r = risk_measures(b, y)
    assert r.modified_duration == pytest.approx(-(up - dn) / (2 * h * p0), rel=1e-6, abs=1e-8)
    assert r.convexity == pytest.approx((up - 2 * p0 + dn) / (h * h * p0), rel=1e-3, abs=5e-5)
    assert r.dv01 == pytest.approx(-(up - dn) / (2 * h) * 1e-4, rel=1e-6, abs=1e-10)
    assert r.yield_elasticity == pytest.approx(-r.modified_duration * y)
    assert r.macaulay_duration >= 0.0 and r.convexity >= 0.0


@SET
@given(ts_with_settlement(), st.floats(0.01, 5000.0, allow_nan=False))
def test_I7_unique_ytm_or_typed_error_never_nan(case, price):
    b = _block(*case)
    try:
        y = ytm_from_dirty(b, price)
    except BondPXError:
        return  # a typed, documented refusal is acceptable
    assert math.isfinite(y)
    # Near the compounding limit (y -> -f) 1 + y/f keeps only ~1e-10 relative precision as a
    # double, so the price consistency achievable through a returned yield is ~1e-8, not 1e-12.
    assert dirty_from_yield(b, y) == pytest.approx(price, rel=1e-7, abs=1e-9)


def _fingerprint_script() -> str:
    return (
        "import hashlib\n"
        "from datetime import date\n"
        "from bondpx.models import parse_termsheet\n"
        "from bondpx.core import compile_cashflows, dirty_from_yield, risk_measures, ytm_from_dirty\n"
        "h = hashlib.sha256()\n"
        "for dc in ('ACT_ACT_ICMA','THIRTY_360_US','ACT_ACT_INDIA','ACT_365F'):\n"
        "    ts = parse_termsheet(dict(id='D', issue_date='2021-02-28', maturity='2031-08-31', coupon_rate=0.0825, frequency=2,\n"
        "        day_count=dc, calendar='IN', eom=False))\n"
        "    for s in (date(2026,12,7), date(2027,5,3)):\n"
        "        b = compile_cashflows(ts, s)\n"
        "        d = dirty_from_yield(b, 0.0791)\n"
        "        r = risk_measures(b, 0.0791)\n"
        "        h.update(repr((d, ytm_from_dirty(b, d), r)).encode())\n"
        "print(h.hexdigest())\n"
    )


def test_I10_determinism_across_processes():
    src = str(Path(__file__).parent.parent / "src")
    digests = set()
    for seed in ("0", "1", "random"):
        env = {**os.environ, "PYTHONPATH": src, "PYTHONHASHSEED": seed}
        out = subprocess.run([sys.executable, "-c", _fingerprint_script()], env=env, capture_output=True, text=True, check=True)
        digests.add(out.stdout.strip())
    assert len(digests) == 1 and len(next(iter(digests))) == 64


def test_I3b_all_conventions_monotone_smoke():
    for dc in DayCount:
        ts = make_ts(day_count=dc.value)
        b = compile_cashflows(ts, date(2026, 12, 7))
        prices = [dirty_from_yield(b, y / 100) for y in range(-3, 40)]
        assert all(a > c for a, c in zip(prices, prices[1:]))

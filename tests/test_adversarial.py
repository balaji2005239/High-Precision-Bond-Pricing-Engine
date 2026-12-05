"""Adversarial inputs: every bad input must give a typed BondPXError, never NaN/inf/garbage/crash."""
from __future__ import annotations

import math
from datetime import date

import pytest

from bondpx.core import (
    ZeroCurve,
    clean_from_yield,
    compile_cashflows,
    price_on_curve,
    ytm_from_dirty,
    z_spread,
)
from bondpx.core.pricing import dirty_from_yield
from bondpx.errors import BondPXError, ValidationError
from bondpx.models import parse_quote, parse_termsheet
from tests.conftest import make_ts

BASE = dict(id="X", issue_date="2022-03-15", maturity="2032-03-15", coupon_rate=0.07)


def bad(**kw):
    d = dict(BASE); d.update(kw)
    return d


@pytest.mark.parametrize("override", [
    dict(face=-100.0), dict(face=0.0), dict(face=float("nan")), dict(face=float("inf")),
    dict(coupon_rate=-0.01), dict(coupon_rate=1.5), dict(coupon_rate=float("nan")),
    dict(maturity="2022-03-15"), dict(maturity="2020-01-01"),
    dict(day_count="ACT/999"), dict(calendar="MARS"), dict(frequency=3), dict(frequency=0),
    dict(bdc="SOMETIMES"), dict(issue_date="not-a-date"), dict(maturity="2032-02-30"),
    dict(bogus_field=1), dict(id=""), dict(stub="MIDDLE"),
    dict(amortization=[{"date": "2040-01-01", "fraction": 0.5}]),
    dict(amortization=[{"date": "2025-01-01", "fraction": 0.6}, {"date": "2026-01-01", "fraction": 0.6}]),
    dict(amortization=[{"date": "2026-01-01", "fraction": 0.2}, {"date": "2025-01-01", "fraction": 0.2}]),
])
def test_bad_term_sheet_is_typed_validation_error(override):
    with pytest.raises(ValidationError):
        parse_termsheet(bad(**override))


@pytest.mark.parametrize("raw", [
    {"type": "yield", "value": float("nan")}, {"type": "yield", "value": float("inf")},
    {"type": "swap_rate", "value": 1.0}, {"type": "yield"}, {"value": 1.0}, {"type": "yield", "value": "abc"},
    {"type": "yield", "value": 0.07, "extra": 1},
])
def test_bad_quote_is_typed_validation_error(raw):
    with pytest.raises(ValidationError):
        parse_quote(raw)


def test_validation_error_names_the_field():
    with pytest.raises(ValidationError, match="coupon_rate"):
        parse_termsheet(bad(coupon_rate=-1))


def test_settlement_outside_life_is_rejected():
    ts = make_ts()
    with pytest.raises(ValidationError):
        compile_cashflows(ts, date(2022, 3, 14))  # before issue
    with pytest.raises(ValidationError):
        compile_cashflows(ts, date(2032, 3, 15))  # on maturity
    with pytest.raises(ValidationError):
        compile_cashflows(ts, date(2040, 1, 1))


def test_yield_at_or_below_compounding_limit_is_rejected():
    b = compile_cashflows(make_ts(), date(2024, 1, 10))
    for y in (-2.0, -1.0, -0.5 - 1e-12, -1e9):  # f=2 => limit is -f = -2.0 ; -2.0 and below invalid
        if y <= -2.0:
            with pytest.raises(BondPXError):
                dirty_from_yield(b, y)
    for y in (float("nan"), float("inf"), -float("inf")):
        with pytest.raises(BondPXError):
            dirty_from_yield(b, y)


@pytest.mark.parametrize("price", [0.0, -5.0, float("nan"), float("inf"), -float("inf")])
def test_nonpositive_or_nonfinite_price_is_typed_error(price):
    b = compile_cashflows(make_ts(), date(2024, 1, 10))
    with pytest.raises(BondPXError):
        ytm_from_dirty(b, price)


def test_absurd_prices_never_return_wrong_numbers():
    b = compile_cashflows(make_ts(), date(2024, 1, 10))
    for price in (1e-300, 1e-12, 1e12, 1e300):
        try:
            y = ytm_from_dirty(b, price)
        except BondPXError:
            continue
        assert math.isfinite(y)
        assert dirty_from_yield(b, y) == pytest.approx(price, rel=1e-6)


@pytest.mark.parametrize("tenors,rates", [
    ([], []), ([1.0, 2.0], [0.05]), ([2.0, 1.0], [0.05, 0.06]), ([1.0, 1.0], [0.05, 0.06]),
    ([1.0, float("nan")], [0.05, 0.06]), ([1.0, 2.0], [0.05, float("nan")]), ([0.0, 1.0], [0.05, 0.06]),
    ([-1.0, 1.0], [0.05, 0.06]), ([1.0, float("inf")], [0.05, 0.06]),
])
def test_bad_curve_is_typed_error(tenors, rates):
    with pytest.raises(ValidationError):
        ZeroCurve(tuple(tenors), tuple(rates))


def test_curve_pricing_and_z_spread_round_trip_and_bad_price():
    b = compile_cashflows(make_ts(), date(2024, 1, 10))
    curve = ZeroCurve((0.5, 2.0, 10.0), (0.06, 0.065, 0.07))
    p = price_on_curve(b, curve, 0.0123)
    assert z_spread(b, curve, p) == pytest.approx(0.0123, abs=1e-9)
    for bad_price in (0.0, -1.0, float("nan")):
        with pytest.raises(BondPXError):
            z_spread(b, curve, bad_price)


def test_clean_price_matches_dirty_minus_accrued_exactly():
    b = compile_cashflows(make_ts(), date(2024, 1, 10))
    assert clean_from_yield(b, 0.08) == dirty_from_yield(b, 0.08) - b.accrued

"""Property tests: the numpy batch compiler must equal the scalar reference on ANY input.

Unlike tests/test_vcompile.py (seeded random bonds), Hypothesis searches for counter-examples and
shrinks them: settlement before issue / after maturity / inside holiday gaps, EOM and 29-31st dates,
stubs of every length, every day count, calendar and business-day rule, ex-coupon windows.
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bondpx.core import compile_cashflows, dirty_from_yield
from bondpx.core.vcompile import compile_batch
from bondpx.dates.calendar import BDC
from bondpx.engines import BatchBook, dirty_from_yields
from bondpx.errors import BondPXError

from .conftest import ALL_CONVENTIONS, make_ts

SET = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


@st.composite
def any_term_sheet(draw):
    issue = date(2005, 1, 1) + timedelta(days=draw(st.integers(0, 365 * 24)))
    maturity = issue + timedelta(days=draw(st.integers(1, 365 * 30)))
    freq = draw(st.sampled_from([1, 2, 4, 12]))
    dc = draw(st.sampled_from(ALL_CONVENTIONS))
    if dc.value == "ACT_ACT_INDIA" and freq == 12:
        freq = 2
    kw = dict(
        id="P", issue_date=issue.isoformat(), maturity=maturity.isoformat(),
        coupon_rate=draw(st.sampled_from([0.0, 0.0125, 0.0725, 0.1999])), frequency=freq, day_count=dc.value,
        calendar=draw(st.sampled_from(["NONE", "WEEKENDS", "IN"])), bdc=draw(st.sampled_from([b.value for b in BDC])),
        eom=draw(st.booleans()),
    )
    if draw(st.booleans()):
        kw["maturity_bdc"] = draw(st.sampled_from([b.value for b in BDC]))
    if draw(st.integers(0, 5)) == 0:
        kw["stub"] = "LONG_FIRST"
    if draw(st.integers(0, 5)) == 0:
        kw["record_date_days"] = draw(st.integers(1, 31))
    try:
        return make_ts(**kw)
    except BondPXError:
        return make_ts(**{**kw, "stub": "SHORT_FIRST"})  # e.g. LONG_FIRST + ICMA is refused by design


def _settle(ts, offset):
    return ts.issue_date + timedelta(days=offset)


@SET
@given(st.lists(any_term_sheet(), min_size=1, max_size=6), st.integers(-30, 365 * 31), st.sampled_from(["scheduled", "payment"]))
def test_batch_compiler_equals_scalar_reference(terms, offset, basis):
    settle = _settle(terms[0], offset)
    batch = compile_batch(terms, settle, basis)
    for q, ts in enumerate(terms):
        try:
            want = compile_cashflows.__wrapped__(ts, settle, basis)
        except BondPXError as exc:
            assert type(batch.errors.get(q)) is type(exc), (ts, settle, basis)
            continue
        assert q not in batch.errors, (ts, settle, basis)
        k = len(want.cf)
        np.testing.assert_allclose(batch.cf[q, :k], want.cf, rtol=1e-12, atol=1e-12)
        np.testing.assert_allclose(batch.exp[q, :k], want.exponents, rtol=1e-12, atol=1e-12)
        assert batch.accrued[q] == pytest.approx(want.accrued, abs=1e-12)
        assert not batch.cf[q, k:].any() and not batch.exp[q, k:].any()  # padding is exactly zero


@SET
@given(any_term_sheet(), st.integers(0, 365 * 30), st.floats(-0.02, 0.30, allow_nan=False))
def test_batch_price_equals_scalar_price(ts, offset, y):
    settle = _settle(ts, offset)
    try:
        want_block = compile_cashflows.__wrapped__(ts, settle, "scheduled")
        want = dirty_from_yield(want_block, y)
    except BondPXError:
        with pytest.raises(BondPXError):
            BatchBook.from_terms([ts], settle, "scheduled")
        return
    book = BatchBook.from_terms([ts], settle, "scheduled")
    got = float(dirty_from_yields(book, np.array([y]))[0])
    assert got == pytest.approx(want, rel=1e-12, abs=1e-12)


@SET
@given(st.lists(any_term_sheet(), min_size=2, max_size=5), st.integers(0, 365 * 20))
def test_result_does_not_depend_on_batch_order_or_company(terms, offset):
    """A bond's compiled row is the same alone, in a batch, and in a reversed batch."""
    settle = _settle(terms[0], offset)
    fwd = compile_batch(terms, settle, "payment")
    rev = compile_batch(terms[::-1], settle, "payment")
    n = len(terms)
    for q in range(n):
        alone = compile_batch([terms[q]], settle, "payment")
        for other, idx in ((fwd, q), (rev, n - 1 - q)):
            assert (idx in other.errors) == (0 in alone.errors)
            if 0 in alone.errors:
                assert type(alone.errors[0]) is type(other.errors[idx])
                continue
            k = int(np.flatnonzero(alone.cf[0])[-1]) + 1 if alone.cf[0].any() else 1
            np.testing.assert_array_equal(other.cf[idx, :k], alone.cf[0, :k])
            np.testing.assert_array_equal(other.exp[idx, :k], alone.exp[0, :k])
            assert other.accrued[idx] == alone.accrued[0]

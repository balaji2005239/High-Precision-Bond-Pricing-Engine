"""I11: the vectorised engine agrees with the scalar reference engine on every bond."""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from bondpx.core import compile_cashflows, dirty_from_yield, risk_measures
from bondpx.engines import (
    BatchBook,
    dirty_from_yields,
    modified_durations,
    price_bond,
    yields_from_dirty,
)
from bondpx.errors import BondPXError
from bondpx.models import Quote
from tests.conftest import make_ts, ts_with_settlement


@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much])
@given(st.lists(ts_with_settlement(), min_size=1, max_size=12), st.floats(-0.03, 0.4))
def test_I11_batch_matches_scalar(cases, y):
    blocks = []
    for ts, st_ in cases:
        try:
            b = compile_cashflows(ts, st_)
        except BondPXError:
            continue
        if (b.exponents > 0).any():
            blocks.append(b)
    if not blocks:
        return
    book = BatchBook.from_blocks(blocks)
    ys = np.full(len(book), y)
    got = dirty_from_yields(book, ys)
    for i, b in enumerate(blocks):
        assert got[i] == pytest.approx(dirty_from_yield(b, y), rel=1e-12, abs=1e-12)
    md = modified_durations(book, ys)
    for i, b in enumerate(blocks):
        assert md[i] == pytest.approx(risk_measures(b, y).modified_duration, rel=1e-9)
    back = yields_from_dirty(book, got)
    for i, b in enumerate(blocks):
        assert dirty_from_yield(b, float(back[i])) == pytest.approx(got[i], rel=1e-8)


def test_batch_yield_extremes_fall_back_to_scalar_not_garbage():
    ts = make_ts()
    b = compile_cashflows(ts, date(2024, 1, 10))
    book = BatchBook.from_blocks([b, b, b])
    prices = np.array([100.0, 1e-6, 1e9])
    try:
        y = yields_from_dirty(book, prices)
    except BondPXError:
        return  # a typed refusal is acceptable for unrepresentable prices
    for i in range(3):
        assert dirty_from_yield(b, float(y[i])) == pytest.approx(prices[i], rel=1e-6)


def test_scalar_engine_quote_types_agree():
    ts = make_ts()
    sd = date(2024, 1, 10)
    r1 = price_bond(ts, sd, Quote(type="yield", value=0.0812))
    r2 = price_bond(ts, sd, Quote(type="clean_price", value=r1.clean))
    r3 = price_bond(ts, sd, Quote(type="dirty_price", value=r1.dirty))
    for r in (r2, r3):
        assert r.ytm == pytest.approx(r1.ytm, abs=1e-10)
        assert r.dirty == pytest.approx(r1.dirty, abs=1e-9)
    assert r1.dirty == pytest.approx(r1.clean + r1.accrued, abs=1e-12)


def test_length_buckets_change_speed_not_numbers():
    """Kernels work on rows grouped by real length (the padding is never multiplied). The result must
    equal the plain full-width formula, and every row must be in exactly one bucket."""
    from datetime import date

    import numpy as np

    from bondpx.datagen import gen_termsheets
    from bondpx.engines import BatchBook, dirty_from_yields, modified_durations
    from bondpx.models import parse_termsheet

    terms = [parse_termsheet(r) for r in gen_termsheets(9000, seed=8)]
    book = BatchBook.from_terms(terms, date(2026, 12, 7), on_error="skip")
    rows = np.concatenate([ix for ix, _ in book.buckets])
    assert np.array_equal(np.sort(rows), np.arange(len(book)))
    for ix, w in book.buckets:
        assert not book.cf[ix, w:].any()  # nothing real is cut off
    y = np.random.default_rng(2).uniform(0.03, 0.12, len(book))
    lb = np.log(1.0 + y / book.freq)[:, None]
    w = book.cf * np.exp(-book.exp * lb)
    np.testing.assert_allclose(dirty_from_yields(book, y), w.sum(axis=1), rtol=4e-15, atol=0)
    md = (w * book.exp).sum(axis=1) / (book.freq * (1.0 + y / book.freq) * w.sum(axis=1))
    np.testing.assert_allclose(modified_durations(book, y), md, rtol=4e-15, atol=0)

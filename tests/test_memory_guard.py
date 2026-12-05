"""Batch memory is bounded: an over-budget book is refused with a typed error, and the sliced path
prices any book within the budget with numbers identical to the unsliced engine."""
from __future__ import annotations

import tracemalloc
from datetime import date

import numpy as np
import pytest

from bondpx.core import compile_cashflows, dirty_from_yield
from bondpx.datagen import gen_termsheets
from bondpx.engines import BatchBook, dirty_from_yields, dirty_from_yields_sliced, iter_books
from bondpx.errors import CapacityError
from bondpx.models import parse_termsheet

S = date(2026, 12, 7)
LONG = parse_termsheet({"id": "CENTURY", "issue_date": "2000-01-15", "maturity": "2099-12-15", "coupon_rate": 0.06,
                        "frequency": 12, "day_count": "ACT_365F", "calendar": "NONE", "bdc": "UNADJUSTED"})


def _short_book(n: int, seed: int = 3):
    return [parse_termsheet(r) for r in gen_termsheets(n, seed=seed)]


def test_one_century_bond_makes_an_unsliced_book_over_budget_a_typed_error():
    terms = [LONG, *_short_book(4000)]
    with pytest.raises(CapacityError, match="iter_books"):
        BatchBook.from_terms(terms, S, on_error="skip", max_bytes=16 << 20)  # needs ~60 MiB


def test_sliced_pricing_stays_within_budget_and_matches_unsliced():
    terms = [*_short_book(3000), LONG, *_short_book(3000, seed=4)]
    y = np.random.default_rng(1).uniform(0.03, 0.12, len(terms))
    budget = 4 << 20  # 4 MiB, far below the ~45 MiB an unsliced book needs

    tracemalloc.start()
    got, priced = dirty_from_yields_sliced(terms, S, y, max_bytes=budget)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    full = BatchBook.from_terms(terms, S, on_error="skip", max_bytes=None)
    want = np.zeros(len(terms))
    want[full.source_index] = dirty_from_yields(full, y[full.source_index])
    assert np.array_equal(priced[full.source_index], np.ones(len(full), dtype=bool))
    assert priced.sum() == len(full)
    # Cash flows are bit-identical (next test); prices may differ in the last bit only, because numpy
    # sums rows padded to a different width in a different order.
    np.testing.assert_allclose(got, want, rtol=2e-15, atol=0)
    assert peak < 6 * budget  # bounded by the budget (plus inputs/outputs), not by N x longest schedule
    i = terms.index(LONG)
    assert got[i] == pytest.approx(dirty_from_yield(compile_cashflows(LONG, S), y[i]), rel=1e-12)


def test_every_slice_respects_the_budget_rows_map_back_and_cash_flows_are_identical():
    terms = [*_short_book(2000), LONG]
    full = BatchBook.from_terms(terms, S, on_error="skip", max_bytes=None)
    pos = {int(s): r for r, s in enumerate(full.source_index)}
    seen = []
    for book in iter_books(terms, S, max_bytes=1 << 20):
        assert book.cf.nbytes + book.exp.nbytes <= 1 << 20
        assert tuple(terms[int(i)].id for i in book.source_index) == book.ids
        k = book.cf.shape[1]
        for r, src in enumerate(book.source_index):
            fr = pos[int(src)]
            assert np.array_equal(book.cf[r], full.cf[fr, :k]) and not full.cf[fr, k:].any()
            assert np.array_equal(book.exp[r], full.exp[fr, :k]) and book.accrued[r] == full.accrued[fr]
        seen.extend(book.source_index.tolist())
    assert len(seen) == len(set(seen))  # no bond priced twice


def test_budget_too_small_for_one_bond_is_typed():
    with pytest.raises(CapacityError):
        list(iter_books([LONG], S, max_bytes=1024))

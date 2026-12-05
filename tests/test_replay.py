"""Tick replay under dynamic workloads: state must equal a full reprice, bit for bit, in any batching."""
from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from bondpx.datagen import gen_termsheets
from bondpx.engines import BatchBook, clean_from_yields
from bondpx.engines.replay import PATTERNS, TickReplay, tick_stream
from bondpx.errors import PricingError, ValidationError
from bondpx.models import parse_termsheet

S = date(2026, 12, 7)


@pytest.fixture(scope="module")
def book():
    b = BatchBook.from_terms([parse_termsheet(r) for r in gen_termsheets(3000, seed=21)], S, on_error="skip")
    return b.select((b.exp > 0).any(axis=1))


def _replay(book, idx, y, batches):
    tr = TickReplay.start(book, np.full(len(book), 0.07))
    out = []
    s = 0
    for n in batches:
        out.append(tr.apply(idx[s:s + n], y[s:s + n]))
        s += n
    return tr, np.concatenate(out)


@pytest.mark.parametrize("pattern", PATTERNS)
def test_replay_state_equals_full_reprice_bit_for_bit(book, pattern):
    idx, y, batches = tick_stream(len(book), 60_000, pattern, seed=4)
    tr, _ = _replay(book, idx, y, batches)
    want_y = np.full(len(book), 0.07)
    for i, v in zip(idx.tolist(), y.tolist()):  # sequential reference: last tick per bond wins
        want_y[i] = v
    assert np.array_equal(tr.yields, want_y)
    assert np.array_equal(tr.clean, clean_from_yields(book, want_y))


@pytest.mark.parametrize("pattern", PATTERNS)
def test_batching_does_not_change_anything(book, pattern):
    idx, y, batches = tick_stream(len(book), 20_000, pattern, seed=5)
    a, pa = _replay(book, idx, y, batches)
    b, pb = _replay(book, idx, y, [len(idx)])  # one giant batch
    c, pc = _replay(book, idx, y, [1] * len(idx))  # one tick at a time
    for other, p in ((b, pb), (c, pc)):
        assert np.array_equal(a.yields, other.yields) and np.array_equal(a.clean, other.clean)
        assert np.array_equal(pa, p)  # every tick's own price too


def test_skewed_stream_really_repeats_bonds_within_a_batch(book):
    idx, _, batches = tick_stream(len(book), 10_000, "skewed", seed=6)
    first = idx[: batches[0]]
    assert len(np.unique(first)) < 0.5 * len(first)  # duplicates: last-write-wins is exercised
    top = np.bincount(idx, minlength=len(book))
    assert np.sort(top)[-len(book) // 100:].sum() > 0.5 * len(idx)  # top 1% of bonds take most ticks


def test_bad_ticks_are_typed_errors(book):
    tr = TickReplay.start(book, np.full(len(book), 0.07))
    with pytest.raises(ValidationError):
        tr.apply(np.array([len(book)]), np.array([0.07]))
    with pytest.raises(ValidationError):
        tr.apply(np.array([-1]), np.array([0.07]))
    with pytest.raises(ValidationError):
        tr.apply(np.array([0, 1]), np.array([0.07]))
    with pytest.raises(PricingError):
        tr.apply(np.array([0]), np.array([np.nan]))
    with pytest.raises(PricingError):
        tr.apply(np.array([0]), np.array([-1e6]))
    with pytest.raises(ValidationError):
        tick_stream(10, 10, "chaotic")

"""The vectorised compiler must reproduce the scalar compiler on every bond it accepts."""
from __future__ import annotations

import random
from datetime import date, timedelta

import numpy as np
import pytest

from bondpx.core import compile_cashflows
from bondpx.core.vcompile import compile_batch
from bondpx.datagen import DAY_COUNTS
from bondpx.errors import BondPXError
from bondpx.models import parse_termsheet


def _random_terms(n: int, seed: int):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        issue = date(2018, 1, 1) + timedelta(days=rng.randint(0, 3000))
        mat = issue + timedelta(days=rng.randint(40, 365 * rng.choice([3, 10, 30])))
        raw = {
            "id": f"V{i}", "issue_date": issue.isoformat(), "maturity": mat.isoformat(),
            "coupon_rate": rng.choice([0.0, 0.05, 0.0825, 0.12]),
            "frequency": rng.choice([1, 2, 4, 12]),
            "day_count": rng.choice(DAY_COUNTS),
            "calendar": rng.choice(["NONE", "WEEKENDS", "IN"]),
            "bdc": rng.choice(["UNADJUSTED", "FOLLOWING", "PRECEDING", "MODIFIED_FOLLOWING", "MODIFIED_PRECEDING"]),
            "eom": rng.random() < 0.3,
        }
        if rng.random() < 0.3:
            raw["maturity_bdc"] = rng.choice(["PRECEDING", "FOLLOWING", "UNADJUSTED"])
        if raw["day_count"] == "ACT_ACT_INDIA" and raw["frequency"] == 12:
            raw["frequency"] = 4
        out.append(parse_termsheet(raw))
    return out


@pytest.mark.parametrize("basis", ["scheduled", "payment"])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_vectorised_matches_scalar(basis, seed):
    terms = _random_terms(500, seed)
    rng = random.Random(seed + 100)
    for settle in (date(2026, 12, 7), date(2026, 3, 1) + timedelta(days=rng.randint(0, 600)), date(2019, 6, 28)):
        batch = compile_batch(terms, settle, basis)
        assert batch.fast >= 0.7 * (len(terms) - len(batch.errors))  # the fast path is the common path
        for q, ts in enumerate(terms):
            try:
                want = compile_cashflows.__wrapped__(ts, settle, basis)
            except BondPXError as exc:
                assert type(batch.errors[q]) is type(exc), (ts.id, settle)
                continue
            assert q not in batch.errors, (ts.id, settle)
            k = len(want.cf)
            assert np.allclose(batch.cf[q, :k], want.cf, rtol=1e-12, atol=1e-12), (ts.id, settle, "cf")
            assert np.allclose(batch.exp[q, :k], want.exponents, rtol=1e-12, atol=1e-12), (ts.id, settle, "exp")
            assert not batch.cf[q, k:].any() and not batch.exp[q, k:].any()
            assert abs(batch.accrued[q] - want.accrued) <= 1e-12 * max(1.0, want.accrued), (ts.id, settle)


def test_amortising_and_long_first_use_scalar_path():
    raw = {"id": "A", "issue_date": "2024-01-15", "maturity": "2029-01-15", "coupon_rate": 0.08, "frequency": 2,
           "day_count": "THIRTY_360_US", "calendar": "NONE", "bdc": "UNADJUSTED",
           "amortization": [{"date": "2027-01-15", "fraction": 0.3}]}
    ts = parse_termsheet(raw)
    b = compile_batch([ts], date(2026, 12, 7), "scheduled")
    assert b.fallback == 1 and b.fast == 0
    want = compile_cashflows(ts, date(2026, 12, 7), "scheduled")
    assert np.allclose(b.cf[0, : len(want.cf)], want.cf)


def test_batchbook_from_terms_prices_like_from_blocks_and_skips_errors():
    from bondpx.engines import BatchBook, dirty_from_yields

    terms = _random_terms(300, 9)
    s = date(2026, 12, 7)
    book = BatchBook.from_terms(terms, s, "scheduled", on_error="skip")
    ok = [t for q, t in enumerate(terms) if q in set(book.source_index.tolist())]
    ref = BatchBook.from_blocks([compile_cashflows(t, s, "scheduled") for t in ok])
    y = np.full(len(ok), 0.07)
    assert np.allclose(dirty_from_yields(book, y), dirty_from_yields(ref, y), rtol=1e-12)
    assert len(ok) < len(terms)  # some random bonds are matured: they were skipped, not priced
    with pytest.raises(BondPXError):
        BatchBook.from_terms(terms, s, "scheduled")
    assert type(book.blocks[0]).__name__ == "CashflowBlock"  # lazy scalar block for solver fallback

"""The settlement-aware schedule must give exactly the same priced cash flows as the full one."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from bondpx.core import compile_cashflows
from bondpx.datagen import gen_termsheets
from bondpx.errors import BondPXError
from bondpx.models import parse_termsheet
from bondpx.schedule.generator import generate_schedule, schedule_for_settlement


def _reference(ts, settlement, basis):
    """compile_cashflows against the full schedule (the pre-optimisation behaviour)."""
    import bondpx.core.compile as c

    orig = c.schedule_for_settlement
    c.schedule_for_settlement = lambda t, s: generate_schedule(t)
    try:
        return c.compile_cashflows.__wrapped__(ts, settlement, basis)
    finally:
        c.schedule_for_settlement = orig


@pytest.mark.parametrize("basis", ["scheduled", "payment"])
def test_lazy_compile_matches_full_schedule(basis):
    checked = 0
    for r in gen_termsheets(600, seed=11):
        ts = parse_termsheet(r)
        for off in (0, 40, 400, 1500):
            s = ts.issue_date + timedelta(days=off)
            try:
                want = _reference(ts, s, basis)
            except BondPXError:
                with pytest.raises(BondPXError):
                    compile_cashflows.__wrapped__(ts, s, basis)
                continue
            got = compile_cashflows.__wrapped__(ts, s, basis)
            for f in ("cf", "exponents", "years"):
                assert np.array_equal(getattr(got, f), getattr(want, f)), (ts.id, off, f)
            assert got.pay_dates == want.pay_dates and got.accrued == want.accrued
            assert got.outstanding == want.outstanding
            checked += 1
    assert checked > 1000


def test_skipped_periods_are_only_ancient_ones():
    ts = parse_termsheet(next(iter(gen_termsheets(1, seed=2))))
    s = ts.issue_date + timedelta(days=900)
    full, lazy = generate_schedule(ts), schedule_for_settlement(ts, s)
    assert len(full) == len(lazy)
    for a, b in zip(full, lazy):
        if b.coupon == 0.0 and a.coupon != 0.0:
            assert (s - a.accrual_end).days > 400
        else:
            assert tuple(a) == tuple(b)
    assert date  # keep import used


def test_compile_many_preserves_order_and_isolates_errors():
    from bondpx.core import compile_cashflows, compile_many

    terms = [parse_termsheet(r) for r in gen_termsheets(60, seed=5)]
    s = date(2026, 12, 7)
    out = compile_many(terms, s, "payment", workers=4)  # < 2000 bonds: runs in-process
    assert len(out) == len(terms)
    for ts, r in zip(terms, out):
        try:
            want = compile_cashflows(ts, s, "payment")
        except BondPXError as exc:
            assert type(r) is type(exc)
        else:
            assert r.bond_id == ts.id and np.array_equal(r.cf, want.cf)


def test_compile_many_process_pool_matches_in_process():
    from bondpx.core import compile_many

    terms = [parse_termsheet(r) for r in gen_termsheets(2100, seed=6)]
    s = date(2026, 12, 7)
    a = compile_many(terms, s, "payment", workers=1)
    b = compile_many(terms, s, "payment", workers=2)
    assert len(a) == len(b) == len(terms)
    for x, y in zip(a, b):
        if isinstance(x, BondPXError):
            assert type(x) is type(y)
        else:
            assert x.bond_id == y.bond_id and np.array_equal(x.exponents, y.exponents) and x.accrued == y.accrued

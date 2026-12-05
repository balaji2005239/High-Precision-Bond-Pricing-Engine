"""High precision: float64 pricing and yield solving against a 60-digit Decimal reference on 50 bonds.

The reference reuses the compiled cash flows and exponents (those are covered by the schedule, textbook and
QuantLib tests) and redoes the discounting sum exactly in decimal arithmetic, so it measures what float64
costs in the pricing and the yield solve.
"""
from __future__ import annotations

import random
from datetime import date, timedelta
from decimal import Decimal, localcontext

import pytest

from bondpx.core import compile_cashflows, dirty_from_yield
from bondpx.core.solver import ytm_from_dirty
from bondpx.errors import BondPXError

from .conftest import ALL_CONVENTIONS, make_ts

REL_TOL_PRICE = 1e-13
ABS_TOL_YIELD = 1e-11


def _reference_dirty(block, y: float) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 60
        base = Decimal(1) + Decimal(y) / Decimal(block.freq)
        return sum(
            (Decimal(c) * base ** (-Decimal(e)) for c, e in zip(block.cf.tolist(), block.exponents.tolist()) if c),
            Decimal(0),
        )


def _fifty_bonds():
    rng = random.Random(2026)
    out = []
    while len(out) < 50:
        issue = date(2020, 1, 1) + timedelta(days=rng.randrange(0, 2000))
        tenor = rng.randrange(400, 365 * 25)
        ts = make_ts(
            id=f"P{len(out)}",
            issue_date=issue.isoformat(),
            maturity=(issue + timedelta(days=tenor)).isoformat(),
            coupon_rate=round(rng.uniform(0.0, 0.12), 4),
            frequency=rng.choice([1, 2, 4, 12]),
            day_count=rng.choice(ALL_CONVENTIONS).name,
            calendar=rng.choice(["WEEKENDS", "NONE"]),
        )
        settlement = issue + timedelta(days=rng.randrange(1, max(2, tenor - 30)))
        try:
            block = compile_cashflows(ts, settlement)
        except BondPXError:
            continue
        if (block.exponents > 0).any():
            out.append((block, rng.uniform(0.0, 0.2)))
    return out


BONDS = _fifty_bonds()


@pytest.mark.parametrize("block,y", BONDS, ids=[b.bond_id for b, _ in BONDS])
def test_price_matches_decimal_reference(block, y):
    ref = _reference_dirty(block, y)
    got = Decimal(dirty_from_yield(block, y))
    assert abs(got - ref) / ref < REL_TOL_PRICE


@pytest.mark.parametrize("block,y", BONDS, ids=[b.bond_id for b, _ in BONDS])
def test_yield_recovered_from_decimal_price(block, y):
    """Solve for the yield from the exact decimal price; it must return the yield that generated it."""
    price = float(_reference_dirty(block, y))
    assert abs(ytm_from_dirty(block, price) - y) < ABS_TOL_YIELD

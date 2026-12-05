"""Regressions for the independent review's findings (independent review): every unsafe input gets a typed error
at the public entry points, and the batch engine keeps the scalar engine's contract (never inf/NaN)."""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pytest
from typer.testing import CliRunner

from bondpx.cli import app
from bondpx.engines import BatchBook, dirty_from_yields, modified_durations, yields_from_dirty
from bondpx.errors import PricingError, ValidationError
from bondpx.models import parse_quote, parse_termsheet

from .test_api_cli import _client

GOOD = {"id": "G", "issue_date": "2024-01-15", "maturity": "2029-01-15", "coupon_rate": 0.08}
S = date(2026, 12, 7)


def _book(n=2):
    return BatchBook.from_terms([parse_termsheet({**GOOD, "id": f"G{i}"}) for i in range(n)], S)


def test_batch_never_returns_inf_near_the_compounding_limit():
    long_bond = parse_termsheet({**GOOD, "id": "L30", "maturity": "2056-01-15"})  # 59 semiannual periods
    book = BatchBook.from_terms([long_bond, parse_termsheet(GOOD)], S)
    with pytest.raises(PricingError, match="overflows"):
        dirty_from_yields(book, np.array([-1.99999999999, -1.99999999999]))


@pytest.mark.parametrize("fn", [dirty_from_yields, modified_durations, yields_from_dirty])
def test_batch_rejects_wrong_length_inputs_instead_of_broadcasting(fn):
    with pytest.raises(ValidationError, match="one value per bond"):
        fn(_book(2), np.array([0.05]))


@pytest.mark.parametrize("field,value", [("issue_date", "0001-01-01"), ("maturity", "9999-12-31"),
                                         ("issue_date", "1899-12-31")])
def test_out_of_range_dates_are_typed_validation_errors(field, value):
    with pytest.raises(ValidationError, match="supported range"):
        parse_termsheet({**GOOD, field: value})


@pytest.mark.parametrize("q", [{"type": "yield", "value": 1e300}, {"type": "yield", "value": 1e10},
                               {"type": "yield", "value": -1.0}, {"type": "z_spread", "value": 50},
                               {"type": "clean_price", "value": 0.0}, {"type": "dirty_price", "value": 1e7}])
def test_absurd_quotes_are_refused(q):
    with pytest.raises(ValidationError):
        parse_quote(q)


def test_quote_bounds_still_allow_real_markets():
    for q in ({"type": "yield", "value": -0.005}, {"type": "yield", "value": 2.5},
              {"type": "clean_price", "value": 0.01}, {"type": "z_spread", "value": -0.02}):
        parse_quote(q)


def test_one_bad_date_row_does_not_stop_the_book(tmp_path):
    rows = [{**GOOD, "id": "OK1"}, {**GOOD, "id": "BAD", "issue_date": "0001-01-01"}, {**GOOD, "id": "OK2"}]
    (tmp_path / "termsheets.json").write_text(json.dumps(rows))
    (tmp_path / "quotes.json").write_text(json.dumps({r["id"]: {"type": "yield", "value": 0.07} for r in rows}))
    out = tmp_path / "o"
    r = CliRunner().invoke(app, ["run", "--data", str(tmp_path), "--out", str(out), "--settlement", "2026-12-07"])
    assert r.exit_code == 0, r.output
    res = json.loads((out / "results.json").read_text())
    assert {x["bond_id"] for x in res["results"]} == {"OK1", "OK2"}
    assert [e["id"] for e in res["errors"]] == ["BAD"]


@pytest.mark.parametrize("body_patch", [{"termsheet": {**GOOD, "issue_date": "0001-01-01"}},
                                        {"quote": {"type": "yield", "value": 1e300}},
                                        {"quote": {"type": "yield", "value": 1e10}}])
def test_api_returns_422_not_500_or_nonsense(body_patch):
    body = {"termsheet": GOOD, "quote": {"type": "yield", "value": 0.07}, "settlement": "2026-12-07", **body_patch}
    for path in ("/price", "/analyze"):
        r = _client().post(path, json=body)
        assert r.status_code == 422, (path, r.status_code, r.text)


# --- second independent review (independent review) ---------------------------------------------------
from bondpx.core import compile_cashflows, ytm_from_dirty  # noqa: E402
from bondpx.engines.replay import TickReplay  # noqa: E402

CENTURY = {**GOOD, "id": "C100", "issue_date": "2020-01-15", "maturity": "2119-01-15", "frequency": 1}


@pytest.mark.parametrize("ticks", [[0], [0, 0, 1]])  # single-tick fast path and batch path
def test_replay_refuses_overflow_and_leaves_state_untouched(ticks):
    book = BatchBook.from_terms([parse_termsheet(CENTURY), parse_termsheet(GOOD)], S)
    tr = TickReplay.start(book, np.array([0.07, 0.07]))
    before_y, before_c = tr.yields.copy(), tr.clean.copy()
    with pytest.raises(PricingError, match="overflows"):
        tr.apply(np.array(ticks), np.full(len(ticks), -0.999999999))
    assert np.array_equal(tr.yields, before_y) and np.array_equal(tr.clean, before_c)


@pytest.mark.parametrize("bad", [1e300, 10.5, -1.0, -3.0])
def test_replay_tick_yields_have_the_quote_bounds(bad):
    book = BatchBook.from_terms([parse_termsheet(GOOD)], S)
    tr = TickReplay.start(book, np.array([0.07]))
    with pytest.raises((ValidationError, PricingError)):
        tr.apply(np.array([0]), np.array([bad]))
    assert tr.yields[0] == 0.07


@pytest.mark.parametrize("price", [1e-6, 1e-12, 1e-300])
def test_batch_yield_solver_refuses_what_the_scalar_solver_refuses(price):
    ts = parse_termsheet(CENTURY)
    with pytest.raises(PricingError):
        ytm_from_dirty(compile_cashflows(ts, S), price)
    with pytest.raises(PricingError):
        yields_from_dirty(BatchBook.from_terms([ts], S), np.array([price]))


@pytest.mark.parametrize("y", [np.nan, np.inf, -2.5])
def test_batch_duration_validates_yields(y):
    with pytest.raises(PricingError):
        modified_durations(_book(1), np.array([y]))


def test_face_scales_cash_amounts_not_prices():
    """Second review: `face` was accepted and ignored. Prices stay per 100 (market convention);
    cash amounts for the holding use face and the outstanding fraction."""
    from bondpx.engines import price_bond
    from bondpx.models import Quote

    q = Quote(type="yield", value=0.07)
    small = price_bond(parse_termsheet(GOOD), S, q)
    big = price_bond(parse_termsheet({**GOOD, "face": 1_000_000}), S, q)
    assert big.dirty == small.dirty and big.clean == small.clean
    assert big.settlement_amount == pytest.approx(big.dirty * 10_000)
    assert big.accrued_amount == pytest.approx(big.accrued * 10_000)
    amort = parse_termsheet({**GOOD, "face": 1_000_000, "frequency": 1,
                             "amortization": [{"date": "2026-01-15", "fraction": 0.25}]})
    r = price_bond(amort, S, q)
    assert r.outstanding_pct == pytest.approx(75.0)
    assert r.settlement_amount == pytest.approx(r.dirty / 100 * 1_000_000 * 0.75)


def test_negative_clean_price_carries_a_warning():
    from bondpx.engines import price_bond
    from bondpx.models import Quote

    # annual 8% ACT/365F, mid-period at 1000%: dirty 1.81 < accrued 2.87 (case found by search)
    ts = parse_termsheet({**GOOD, "frequency": 1, "day_count": "ACT_365F", "calendar": "NONE"})
    r = price_bond(ts, date(2026, 7, 4), Quote(type="yield", value=10.0))
    assert r.clean < 0 and any("negative" in w for w in r.warnings)
    assert not price_bond(parse_termsheet(GOOD), S, Quote(type="yield", value=0.07)).warnings

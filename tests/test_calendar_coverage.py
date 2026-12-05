"""Holiday data is sourced for some years only: results must say so instead of silently using weekends."""
from __future__ import annotations

import json
from datetime import date

from typer.testing import CliRunner

from bondpx.cli import app
from bondpx.engines import price_bond
from bondpx.models import Quote

from .conftest import make_ts

Y = Quote(type="yield", value=0.07)


def test_no_note_when_every_remaining_payment_is_in_a_verified_year():
    ts = make_ts(issue_date="2025-06-15", maturity="2026-12-15", calendar="IN")
    assert price_bond(ts, date(2026, 1, 5), Y).warnings == ()


def test_note_names_the_unverified_years():
    ts = make_ts(issue_date="2025-06-15", maturity="2028-06-15", calendar="IN")
    (w,) = price_bond(ts, date(2026, 1, 5), Y).warnings
    assert "verified for 2026 only" in w and "2027, 2028" in w


def test_long_bond_years_are_summarised():
    ts = make_ts(issue_date="2025-06-15", maturity="2040-06-15", calendar="IN")
    (w,) = price_bond(ts, date(2026, 1, 5), Y).warnings
    assert "2027-2040 (14 years)" in w


def test_calendars_without_holiday_data_never_warn():
    for cal in ("NONE", "WEEKENDS"):
        ts = make_ts(issue_date="2025-06-15", maturity="2040-06-15", calendar=cal)
        assert price_bond(ts, date(2026, 1, 5), Y).warnings == ()


def test_note_reaches_results_json_csv_and_console(tmp_path):
    data = tmp_path / "in"
    data.mkdir()
    rows = [{"id": "IN30", "issue_date": "2025-06-15", "maturity": "2030-06-15", "coupon_rate": 0.07, "calendar": "IN"},
            {"id": "WK30", "issue_date": "2025-06-15", "maturity": "2030-06-15", "coupon_rate": 0.07}]
    (data / "termsheets.json").write_text(json.dumps(rows))
    (data / "quotes.json").write_text(json.dumps({r["id"]: {"type": "yield", "value": 0.07} for r in rows}))
    out = tmp_path / "o"
    r = CliRunner().invoke(app, ["run", "--data", str(data), "--out", str(out), "--settlement", "2026-12-07"])
    assert r.exit_code == 0 and "1 bond(s)" in r.output
    res = {x["bond_id"]: x for x in json.loads((out / "results.json").read_text())["results"]}
    assert res["IN30"]["warnings"] and res["WK30"]["warnings"] == []
    assert "weekends only" in (out / "results.csv").read_text()


def test_year_outside_2026_warns_and_prices_exactly_like_weekends():
    """The fallback is the WEEKENDS calendar: same cash flows, same price, plus a warning."""
    kw = dict(issue_date="2027-01-15", maturity="2029-01-15")
    settle = date(2027, 2, 1)
    r_in = price_bond(make_ts(calendar="IN", **kw), settle, Y)
    r_wk = price_bond(make_ts(calendar="WEEKENDS", **kw), settle, Y)
    (w,) = r_in.warnings
    assert "verified for 2026 only" in w and "2027, 2028, 2029" in w
    assert r_wk.warnings == ()
    for f in ("clean", "dirty", "accrued", "ytm", "modified_duration", "dv01"):
        assert getattr(r_in, f) == getattr(r_wk, f), f

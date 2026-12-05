"""Input-loading and CLI error paths: bad files must give typed errors, never tracebacks."""
from __future__ import annotations

import json
from datetime import date

import pytest
from typer.testing import CliRunner

from bondpx.cli import app
from bondpx.errors import ValidationError
from bondpx.service import load_curve, load_quotes, load_termsheets, price_portfolio

HEAD = "id,issue_date,maturity,coupon_rate,frequency,amortization,record_date_days,quote_type,quote_value\n"
GOOD = "A,2024-01-15,2029-01-15,0.08,2,,15,yield,0.07\n"
runner = CliRunner()


def test_csv_bad_amortization_json_rejects_only_that_row(tmp_path):
    f = tmp_path / "termsheets.csv"
    f.write_text(HEAD + GOOD + "B,2024-01-15,2029-01-15,0.08,2,not-json,,yield,0.07\n")
    good, bad, quotes = load_termsheets(f)
    assert [t.id for t in good] == ["A"] and good[0].record_date_days == 15
    assert [b[0] for b in bad] == ["B"] and "amortization" in bad[0][1]
    assert quotes["A"] == {"type": "yield", "value": 0.07}


def test_csv_unparseable_numbers_and_quote_are_row_errors(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text(HEAD + "C,2024-01-15,2029-01-15,abc,2,,,yield,x\n" + "D,2024-01-15,2029-01-15,0.08,2,,,yield,0.07\n")
    good, bad, quotes = load_termsheets(f)
    assert [t.id for t in good] == ["D"] and bad[0][0] == "C" and "C" not in quotes


def test_duplicate_ids_and_non_list_json(tmp_path):
    f = tmp_path / "t.json"
    row = {"id": "A", "issue_date": "2024-01-15", "maturity": "2029-01-15", "coupon_rate": 0.08}
    f.write_text(json.dumps([row, row, "junk"]))
    good, bad, _ = load_termsheets(f)
    assert len(good) == 1 and len(bad) == 2 and "duplicate" in bad[0][1]
    f.write_text(json.dumps({"id": "A"}))
    with pytest.raises(ValidationError, match="JSON list"):
        load_termsheets(f)


def test_unreadable_and_malformed_files_are_typed_errors(tmp_path):
    with pytest.raises(ValidationError, match="cannot read"):
        load_quotes(tmp_path / "missing.json")
    with pytest.raises(ValidationError, match="cannot read"):
        load_termsheets(tmp_path / "missing.csv")
    q = tmp_path / "q.json"
    q.write_text("[1,2]")
    with pytest.raises(ValidationError, match="mapping"):
        load_quotes(q)
    c = tmp_path / "c.json"
    c.write_text(json.dumps({"tenors": [1, 2]}))
    with pytest.raises(ValidationError, match="curve needs"):
        load_curve(c)
    c.write_text(json.dumps({"tenors": ["a"], "rates": [0.1]}))
    with pytest.raises(ValidationError, match="curve needs"):
        load_curve(c)


def test_portfolio_reports_missing_quote_and_bad_quote(tmp_path):
    f = tmp_path / "t.csv"
    f.write_text(HEAD + GOOD + "E,2024-01-15,2029-01-15,0.08,2,,,yield,0.07\n")
    good, _, _ = load_termsheets(f)
    out = price_portfolio(good, {"A": {"type": "bogus", "value": 1}}, date(2026, 12, 7))
    assert not out.results and {i for i, _ in out.errors} == {"A", "E"}


def _run(*args):
    return runner.invoke(app, list(args))


def test_cli_run_input_errors_exit_2(tmp_path):
    r = _run("run", "--data", str(tmp_path), "--out", str(tmp_path / "o"))
    assert r.exit_code != 0  # no term sheets in the folder
    (tmp_path / "termsheets.json").write_text("{not json")
    r = _run("run", "--data", str(tmp_path), "--out", str(tmp_path / "o"))
    assert r.exit_code == 2 and "input error" in r.output
    r = _run("run", "--data", str(tmp_path), "--settlement", "13-45-2026")
    assert r.exit_code != 0


def test_cli_price_paths(tmp_path):
    ts = tmp_path / "b.json"
    ts.write_text(json.dumps({"id": "B", "issue_date": "2024-01-15", "maturity": "2029-01-15", "coupon_rate": 0.08}))
    ok = _run("price", str(ts), "--yield", "0.07", "--settlement", "2026-12-07")
    assert ok.exit_code == 0 and json.loads(ok.output)["bond_id"] == "B"
    assert _run("price", str(ts), "--clean", "99", "--settlement", "2026-12-07").exit_code == 0
    assert _run("price", str(ts), "--dirty", "99", "--settlement", "2026-12-07").exit_code == 0
    assert _run("price", str(ts)).exit_code != 0  # no quote
    assert _run("price", str(ts), "--yield", "0.07", "--clean", "99").exit_code != 0  # two quotes
    assert _run("price", str(tmp_path / "nope.json"), "--yield", "0.07").exit_code == 2
    ts.write_text("{broken")
    assert _run("price", str(ts), "--yield", "0.07").exit_code == 2
    assert _date_today_ok(ts)


def _date_today_ok(ts):
    ts.write_text(json.dumps({"id": "B", "issue_date": "2020-01-15", "maturity": "2099-01-15", "coupon_rate": 0.08}))
    return _run("price", str(ts), "--yield", "0.07", "--settlement", "today").exit_code == 0


def test_cli_bench_writes_report(tmp_path):
    out = tmp_path / "b.json"
    r = _run("bench", "--n", "300", "--ticks", "2000", "--out", str(out))
    assert r.exit_code == 0 and json.loads(out.read_text())["bonds_priced"] > 100


def test_non_object_term_sheet_and_quote_are_typed_errors():
    from bondpx.models import parse_quote, parse_termsheet

    for bad in ("junk", 5, None, [1]):
        with pytest.raises(ValidationError, match="expected an object"):
            parse_termsheet(bad)
        with pytest.raises(ValidationError, match="expected an object"):
            parse_quote(bad)

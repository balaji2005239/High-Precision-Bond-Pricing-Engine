"""Loader and CLI edge cases from the third independent review: encodings, nesting, unwritable output,
a run that prices nothing, and the RFQ file that drives the elasticity fit."""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from bondpx.cli import app
from bondpx.errors import ValidationError
from bondpx.service import load_rfq, load_termsheets

ROW = {"id": "A", "issue_date": "2024-01-01", "maturity": "2030-01-01", "coupon_rate": 0.05}


def test_json_and_csv_with_bom_load(tmp_path):
    (tmp_path / "t.json").write_bytes(b"\xef\xbb\xbf" + json.dumps([ROW]).encode())
    (tmp_path / "t.csv").write_bytes(b"\xef\xbb\xbfid,issue_date,maturity,coupon_rate\nA,2024-01-01,2030-01-01,0.05\n")
    assert load_termsheets(tmp_path / "t.json")[0][0].id == "A"
    assert load_termsheets(tmp_path / "t.csv")[0][0].id == "A"


@pytest.mark.parametrize("name,payload", [("t.json", b"\xff\xfe\x00"), ("t.csv", b"\xff\xfe\x00"), ("t.json", b"[" * 100000)])
def test_undecodable_or_hostile_files_are_typed_errors(tmp_path, name, payload):
    (tmp_path / name).write_bytes(payload)
    with pytest.raises(ValidationError):
        load_termsheets(tmp_path / name)


def test_unwritable_output_folder_exits_2(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "termsheets.json").write_text(json.dumps([ROW]))
    (d / "quotes.json").write_text(json.dumps({"A": {"type": "yield", "value": 0.05}}))
    blocker = tmp_path / "file"
    blocker.write_text("x")
    res = CliRunner().invoke(app, ["run", "--data", str(d), "--out", str(blocker / "sub")])
    assert res.exit_code == 2 and "cannot write" in res.output


def test_run_that_prices_nothing_exits_1(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "termsheets.json").write_text(json.dumps([ROW]))  # no quotes at all
    res = CliRunner().invoke(app, ["run", "--data", str(d), "--out", str(tmp_path / "o")])
    assert res.exit_code == 1 and "no bond was priced" in res.output


def test_elasticity_is_fitted_from_the_rfq_file_not_a_fixed_demo(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "termsheets.json").write_text(json.dumps([ROW]))
    (d / "quotes.json").write_text(json.dumps({"A": {"type": "yield", "value": 0.05}}))
    # exact power law q = 5000 * p^-2.5  ->  fitted elasticity must be -2.5
    rows = [{"price": p, "quantity": 5000 * p ** -2.5} for p in (96, 97, 98, 99, 100, 101, 102, 103)]
    (d / "rfq.json").write_text(json.dumps(rows))
    res = CliRunner().invoke(app, ["run", "--data", str(d), "--out", str(tmp_path / "o")])
    assert res.exit_code == 0 and "-2.500" in res.output and "SYNTHETIC" not in res.output


def test_rfq_loader_rejects_malformed_rows(tmp_path):
    (tmp_path / "r.json").write_text(json.dumps([{"price": 100}]))
    with pytest.raises(ValidationError):
        load_rfq(tmp_path / "r.json")
    (tmp_path / "r2.json").write_text(json.dumps({"price": 100}))
    with pytest.raises(ValidationError):
        load_rfq(tmp_path / "r2.json")

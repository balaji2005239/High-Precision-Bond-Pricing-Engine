from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from bondpx.cli import app

ROOT = Path(__file__).resolve().parents[1]


def _test_client_class():
    """Import TestClient with Starlette's own httpx->httpx2 deprecation notice silenced, so the suite
    also passes under ``pytest -W error``. Only that third-party notice is suppressed."""
    import warnings

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*httpx.*")
        from fastapi.testclient import TestClient
    return TestClient


def test_cli_run_is_deterministic_and_writes_outputs(tmp_path):
    r = CliRunner()
    a = r.invoke(app, ["run", "--data", str(ROOT / "data/samples"), "--out", str(tmp_path / "a")])
    b = r.invoke(app, ["run", "--data", str(ROOT / "data/samples"), "--out", str(tmp_path / "b")])
    assert a.exit_code == 0 and b.exit_code == 0, a.output
    assert (tmp_path / "a/results.json").read_bytes() == (tmp_path / "b/results.json").read_bytes()
    data = json.loads((tmp_path / "a/results.json").read_text())
    # 30 generated + 7 feature bonds priced; the deliberately invalid sample row is rejected, typed
    assert len(data["results"]) == 37
    assert [e["id"] for e in data["errors"]] == ["BAD-MATURITY-BEFORE-ISSUE"]


def test_cli_rejects_bad_rows_without_crashing(tmp_path):
    d = tmp_path / "d"; d.mkdir()
    (d / "termsheets.json").write_text(json.dumps([
        {"id": "OK", "issue_date": "2024-01-01", "maturity": "2030-01-01", "coupon_rate": 0.07},
        {"id": "BAD", "issue_date": "2024-01-01", "maturity": "2020-01-01", "coupon_rate": 0.07},
        {"id": "OK", "issue_date": "2024-01-01", "maturity": "2031-01-01", "coupon_rate": 0.07},
    ]))
    (d / "quotes.json").write_text(json.dumps({"OK": {"type": "yield", "value": 0.08}}))
    res = CliRunner().invoke(app, ["run", "--data", str(d), "--out", str(tmp_path / "o")])
    assert res.exit_code == 0, res.output
    out = json.loads((tmp_path / "o/results.json").read_text())
    assert [r["bond_id"] for r in out["results"]] == ["OK"]
    assert {e["id"] for e in out["errors"]} == {"BAD", "OK"}


def test_cli_csv_input(tmp_path):
    d = tmp_path / "d"; d.mkdir()
    (d / "termsheets.csv").write_text(
        "id,issue_date,maturity,coupon_rate,frequency,day_count,quote_type,quote_value\n"
        "C1,2024-01-01,2030-01-01,0.07,2,ACT_ACT_ICMA,yield,0.08\n"
    )
    res = CliRunner().invoke(app, ["run", "--data", str(d), "--out", str(tmp_path / "o")])
    assert res.exit_code == 0, res.output
    assert len(json.loads((tmp_path / "o/results.json").read_text())["results"]) == 1


def test_cli_missing_data_is_clean_error(tmp_path):
    res = CliRunner().invoke(app, ["run", "--data", str(tmp_path)])
    assert res.exit_code != 0


def test_api_price_and_typed_errors():
    TestClient = _test_client_class()

    from bondpx.api.app import app as api

    c = TestClient(api)
    ts = {"id": "A", "issue_date": "2024-01-01", "maturity": "2030-01-01", "coupon_rate": 0.07}
    ok = c.post("/price", json={"termsheet": ts, "quote": {"type": "yield", "value": 0.08}, "settlement": "2026-12-07"})
    assert ok.status_code == 200 and ok.json()["clean"] > 0
    bad = c.post("/price", json={"termsheet": {**ts, "coupon_rate": -1}, "quote": {"type": "yield", "value": 0.08},
                                 "settlement": "2026-12-07"})
    assert bad.status_code == 422 and bad.json()["detail"]["error"] == "ValidationError"
    assert c.get("/health").json() == {"status": "ok"}


def _client():
    TestClient = _test_client_class()

    from bondpx.api.app import app as api

    return TestClient(api)


def test_ui_page_is_served_and_self_contained():
    r = _client().get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert "Price it" in r.text
    assert "http://" not in r.text.replace("http://www.w3.org/2000/svg", "")  # no external resources


def test_analyze_returns_flows_and_a_consistent_curve():
    ts = {"id": "A", "issue_date": "2024-01-01", "maturity": "2030-01-01", "coupon_rate": 0.07}
    r = _client().post("/analyze", json={"termsheet": ts, "quote": {"type": "yield", "value": 0.08},
                                         "settlement": "2026-12-07"})
    assert r.status_code == 200
    d = r.json()
    ys, ps = d["curve"]["yields"], d["curve"]["clean"]
    assert len(ys) == len(ps) >= 5 and all(a > b for a, b in zip(ps, ps[1:]))  # price falls as yield rises
    assert abs(sum(f["pv"] for f in d["cashflows"]) - d["result"]["dirty"]) < 1e-9
    assert d["cashflows"][-1]["amount"] > 100  # final flow carries principal


def test_analyze_error_and_bad_curve_params():
    c = _client()
    ts = {"id": "A", "issue_date": "2024-01-01", "maturity": "2030-01-01", "coupon_rate": 0.07}
    bad = c.post("/analyze", json={"termsheet": ts, "quote": {"type": "clean_price", "value": -5},
                                   "settlement": "2026-12-07"})
    assert bad.status_code == 422
    huge = c.post("/analyze", json={"termsheet": ts, "quote": {"type": "yield", "value": 0.08},
                                    "settlement": "2026-12-07", "curve_points": 10**6})
    assert huge.status_code == 422


def test_every_ui_preset_prices():
    import json

    presets = _client().get("/presets").json()
    assert len(presets) >= 5
    c = _client()
    for p in presets:
        ts = {"id": "UI", "face": p["face"], "issue_date": p["issue"], "maturity": p["maturity"],
              "coupon_rate": p["coupon"] / 100, "frequency": p["freq"], "day_count": p["dc"],
              "calendar": p["cal"], "bdc": p["bdc"], "eom": False}
        if p.get("rdd"):
            ts["record_date_days"] = p["rdd"]
        if p.get("amort"):
            ts["amortization"] = json.loads(p["amort"])
        q = {"type": p["qtype"], "value": p["qval"] / 100 if p["qtype"] == "yield" else p["qval"]}
        r = c.post("/analyze", json={"termsheet": ts, "quote": q, "settlement": p["settle"]})
        assert r.status_code == 200, (p["name"], r.text)


def test_quantlib_comparison_runs_and_every_disagreement_is_explained():
    from bondpx.bench.ql_compare import run_ql_compare

    r = run_ql_compare(n=400, seed=3, reps=1)
    a = r["agreement"]
    assert r["bonds"] >= 300
    assert "UNEXPLAINED" not in a["disagreements_by_documented_cause"]
    assert a["clean_price_within_1e-8"] >= 0.9 * a["of"]
    assert a["max_abs_diff_where_agreeing"] < 1e-8
    assert a["round_trip_yield_max_abs_error_bondpx_where_prices_agree"] < 1e-9


def test_ex_coupon_preset_is_really_ex_coupon():
    c = _client()
    p = next(q for q in c.get("/presets").json() if q.get("rdd"))
    ts = {"id": "UI", "face": p["face"], "issue_date": p["issue"], "maturity": p["maturity"], "coupon_rate": p["coupon"] / 100,
          "frequency": p["freq"], "day_count": p["dc"], "calendar": p["cal"], "bdc": p["bdc"], "record_date_days": p["rdd"]}
    r = c.post("/analyze", json={"termsheet": ts, "quote": {"type": "yield", "value": p["qval"] / 100}, "settlement": p["settle"]})
    assert r.status_code == 200 and r.json()["result"]["accrued"] < 0
    assert all(cf["date"] > p["settle"] for cf in r.json()["cashflows"]) and r.json()["cashflows"][0]["date"] == "2027-01-15"

"""Schedule generation: SEBI golden rows, stubs, EOM, amortisation, structural invariants (I5, I6)."""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings

from bondpx.dates.calendar import BDC, get_calendar
from bondpx.errors import ValidationError
from bondpx.models import parse_termsheet
from bondpx.schedule import generate_schedule

from .conftest import make_ts, term_sheets

GOLDEN = json.loads((Path(__file__).parent.parent / "data/samples/golden_sebi.json").read_text())


def test_sebi_golden_cash_flows():
    ts = parse_termsheet(GOLDEN["termsheet"])
    periods = generate_schedule(ts)
    rows = GOLDEN["expected_rows"]
    assert len(periods) == len(rows)
    for p, row in zip(periods, rows):
        assert p.pay_date.isoformat() == row["pay_date"]
        assert p.coupon * ts.face / 100.0 == pytest.approx(row["coupon"], abs=0.005)
        assert (p.accrual_end - p.accrual_start).days in (row["days"], row["days"] - 1, row["days"] + 1)
        assert p.principal * ts.face / 100.0 == pytest.approx(row.get("principal", 0.0), abs=0.005)


def test_postponed_coupon_does_not_shift_later_accrual():
    ts = parse_termsheet(GOLDEN["termsheet"])
    third, fourth = generate_schedule(ts)[2:4]
    assert third.accrual_end == date(2016, 11, 13) and third.pay_date == date(2016, 11, 14)  # Sunday -> Monday
    assert fourth.accrual_start == date(2016, 11, 13)  # SEBI clarification: schedule undisturbed


def test_maturity_on_holiday_pays_previous_working_day():
    ts = make_ts(issue_date="2020-01-15", maturity="2022-01-16", bdc="FOLLOWING", maturity_bdc="PRECEDING")
    last = generate_schedule(ts)[-1]
    assert last.accrual_end == date(2022, 1, 16) and last.pay_date == date(2022, 1, 14)  # Sunday -> Friday


def test_short_first_stub_uses_quasi_coupon_reference_period():
    ts = make_ts(issue_date="2015-02-20", maturity="2020-07-20", frequency=2, calendar="NONE")
    first = generate_schedule(ts)[0]
    assert (first.accrual_start, first.accrual_end) == (date(2015, 2, 20), date(2015, 7, 20))
    assert (first.ref_start, first.ref_end) == (date(2015, 1, 20), date(2015, 7, 20))


def test_end_of_month_rule():
    ts = make_ts(issue_date="2020-02-29", maturity="2024-02-29", frequency=1, eom=True, calendar="NONE")
    ends = [p.accrual_end for p in generate_schedule(ts)]
    assert ends == [date(2021, 2, 28), date(2022, 2, 28), date(2023, 2, 28), date(2024, 2, 29)]
    no_eom = make_ts(issue_date="2020-02-29", maturity="2024-02-29", frequency=1, eom=False, calendar="NONE")
    assert [p.accrual_end for p in generate_schedule(no_eom)][0] == date(2021, 2, 28)  # clamped, no drift


def test_long_first_stub_rejected_with_icma_and_merged_otherwise():
    with pytest.raises(ValidationError):
        generate_schedule(make_ts(issue_date="2015-02-20", maturity="2020-07-20", stub="LONG_FIRST"))
    ts = make_ts(issue_date="2015-02-20", maturity="2020-07-20", stub="LONG_FIRST", day_count="ACT_365F", calendar="NONE")
    periods = generate_schedule(ts)
    short = make_ts(issue_date="2015-02-20", maturity="2020-07-20", day_count="ACT_365F", calendar="NONE")
    assert len(periods) == len(generate_schedule(short)) - 1
    assert periods[0].accrual_end == date(2016, 1, 20)


def test_amortising_schedule_conserves_principal():
    ts = make_ts(
        issue_date="2020-01-15", maturity="2024-01-15", frequency=1, calendar="NONE",
        amortization=[{"date": "2022-01-15", "fraction": 0.25}, {"date": "2023-01-15", "fraction": 0.25}],
    )
    periods = generate_schedule(ts)
    assert sum(p.principal for p in periods) == pytest.approx(100.0)
    assert [p.outstanding for p in periods] == [100.0, 100.0, 75.0, 50.0]
    assert periods[2].coupon == pytest.approx(75.0 * 0.07)  # coupon accrues on outstanding


def test_amortization_off_schedule_rejected():
    with pytest.raises(ValidationError):
        generate_schedule(make_ts(amortization=[{"date": "2025-01-03", "fraction": 0.5}]))


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(term_sheets())
def test_schedule_structural_invariants(ts):
    periods = generate_schedule(ts)
    cal = get_calendar(ts.calendar)
    assert periods[0].accrual_start == ts.issue_date and periods[-1].accrual_end == ts.maturity
    for a, b in zip(periods, periods[1:]):
        assert a.accrual_end == b.accrual_start  # contiguous, strictly increasing accrual dates
        assert a.accrual_start < a.accrual_end
        assert a.pay_date <= b.pay_date
    assert sum(p.principal for p in periods) == pytest.approx(100.0)  # I5
    for i, p in enumerate(periods):  # I6: payment dates are business days unless UNADJUSTED
        bdc = ts.effective_maturity_bdc if i == len(periods) - 1 else ts.bdc
        if bdc is not BDC.UNADJUSTED:
            assert cal.is_business_day(p.pay_date)
        assert p.coupon >= 0.0 and p.outstanding > 0.0

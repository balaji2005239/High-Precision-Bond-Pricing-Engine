"""Market spellings of conventions are accepted; ambiguous or unknown ones are still rejected with a typed error."""
from __future__ import annotations

from datetime import date

import pytest

from bondpx.engines import price_bond
from bondpx.errors import ValidationError
from bondpx.models import Quote, parse_termsheet

from .conftest import make_ts

BASE = dict(id="T", issue_date="2024-01-15", maturity="2030-01-15", coupon_rate=0.07, frequency=2)

DAY_COUNTS = {
    "30/360": "THIRTY_360_US", "30/360 US": "THIRTY_360_US", "30U/360": "THIRTY_360_US",
    "30/360 Bond Basis": "THIRTY_360_US", "30E/360": "THIRTY_E_360", "30/360 EU": "THIRTY_E_360",
    "ACT/360": "ACT_360", "Actual/360": "ACT_360", "ACT/365": "ACT_365F", "act/365 fixed": "ACT_365F",
    "Actual/365": "ACT_365F", "ACT/ACT ISDA": "ACT_ACT_ISDA", "Actual/Actual ISDA": "ACT_ACT_ISDA",
    "ACT/ACT ICMA": "ACT_ACT_ICMA", "ACT/ACT ISMA": "ACT_ACT_ICMA", "act-act-icma": "ACT_ACT_ICMA",
    "ACT/ACT INDIA": "ACT_ACT_INDIA", "THIRTY_360_US": "THIRTY_360_US", "ACT_365F": "ACT_365F",
}


@pytest.mark.parametrize("label,canon", DAY_COUNTS.items())
def test_day_count_spellings(label, canon):
    assert parse_termsheet({**BASE, "day_count": label}).day_count.value == canon


@pytest.mark.parametrize("label,canon", [
    ("Modified Following", "MODIFIED_FOLLOWING"), ("modified-following", "MODIFIED_FOLLOWING"),
    ("Mod Following", "MODIFIED_FOLLOWING"), ("following", "FOLLOWING"), ("Preceding", "PRECEDING"),
    ("Unadjusted", "UNADJUSTED"), ("Modified Preceding", "MODIFIED_PRECEDING"),
])
def test_business_day_spellings(label, canon):
    ts = parse_termsheet({**BASE, "bdc": label, "maturity_bdc": label})
    assert ts.bdc.value == canon and ts.maturity_bdc.value == canon


@pytest.mark.parametrize("label,canon", [
    ("MUMBAI", "IN"), ("India", "IN"), ("nse", "IN"), ("IN", "IN"), ("weekends only", "WEEKENDS"),
    ("Weekend", "WEEKENDS"), ("none", "NONE"), ("No Holidays", "NONE"),
])
def test_calendar_spellings(label, canon):
    assert parse_termsheet({**BASE, "calendar": label}).calendar == canon


def test_spelling_prices_exactly_like_the_canonical_name():
    y = Quote(type="yield", value=0.07)
    for label, canon in [("30/360", "THIRTY_360_US"), ("ACT/365", "ACT_365F"), ("Actual/360", "ACT_360")]:
        a = price_bond(make_ts(day_count=label), date(2026, 3, 2), y)
        b = price_bond(make_ts(day_count=canon), date(2026, 3, 2), y)
        assert (a.clean, a.dirty, a.accrued, a.dv01) == (b.clean, b.dirty, b.accrued, b.dv01)


@pytest.mark.parametrize("label", ["ACT/ACT", "Actual/Actual"])
def test_bare_act_act_is_ambiguous_and_refused_with_a_hint(label):
    with pytest.raises(ValidationError, match="ambiguous.*ACT_ACT_ICMA"):
        parse_termsheet({**BASE, "day_count": label})


@pytest.mark.parametrize("field,value", [
    ("day_count", "30/365"), ("day_count", ""), ("day_count", 360), ("bdc", "sideways"), ("calendar", "LONDON"),
    ("frequency", 3), ("frequency", "2"),
])
def test_unknown_labels_are_still_typed_rejections(field, value):
    with pytest.raises(ValidationError, match=field):
        parse_termsheet({**BASE, field: value})

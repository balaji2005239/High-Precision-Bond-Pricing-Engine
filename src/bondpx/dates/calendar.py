"""Holiday calendars and business-day conventions."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from functools import cache
from importlib import resources

from ..errors import ValidationError


class BDC(StrEnum):
    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"
    MODIFIED_PRECEDING = "MODIFIED_PRECEDING"


@dataclass(frozen=True)
class Calendar:
    name: str
    holidays: frozenset[date] = field(default_factory=frozenset)
    weekend_days: frozenset[int] = frozenset({5, 6})  # Monday=0 ... Sunday=6

    def is_business_day(self, d: date) -> bool:
        return d.weekday() not in self.weekend_days and d not in self.holidays

    def _roll(self, d: date, step: int) -> date:
        # Bounded loop: a calendar with every day closed is a configuration error.
        for _ in range(366):
            if self.is_business_day(d):
                return d
            d += timedelta(days=step)
        raise ValidationError(f"calendar {self.name!r} has no business day within a year of {d}")

    def adjust(self, d: date, bdc: BDC) -> date:
        if bdc is BDC.UNADJUSTED or self.is_business_day(d):
            return d
        if bdc is BDC.FOLLOWING:
            return self._roll(d, 1)
        if bdc is BDC.PRECEDING:
            return self._roll(d, -1)
        if bdc is BDC.MODIFIED_FOLLOWING:
            out = self._roll(d, 1)
            return out if out.month == d.month else self._roll(d, -1)
        if bdc is BDC.MODIFIED_PRECEDING:
            out = self._roll(d, -1)
            return out if out.month == d.month else self._roll(d, 1)
        raise ValidationError(f"unknown business-day convention {bdc!r}")


@cache
def _load_holidays(name: str) -> frozenset[date]:
    text = resources.files("bondpx.dates").joinpath(f"holidays_{name}.json").read_text()
    payload = json.loads(text)
    return frozenset(date.fromisoformat(s) for s in payload["holidays"])


@cache
def verified_years(name: str) -> frozenset[int] | None:
    """Years whose holiday list is sourced, or None if the calendar has no holiday data to verify
    (NONE and WEEKENDS are exact by definition)."""
    key = name.strip().upper()
    if key != "IN":
        return None
    text = resources.files("bondpx.dates").joinpath("holidays_IN.json").read_text()
    return frozenset(int(y) for y in json.loads(text)["verified_years"])


@cache
def get_calendar(name: str) -> Calendar:
    key = name.strip().upper()
    if key == "NONE":
        return Calendar("NONE", weekend_days=frozenset())
    if key == "WEEKENDS":
        return Calendar("WEEKENDS")
    if key == "IN":
        return Calendar("IN", holidays=_load_holidays("IN"))
    raise ValidationError(f"unknown calendar {name!r}; expected NONE, WEEKENDS or IN")

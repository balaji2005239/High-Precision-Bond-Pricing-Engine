"""Validated input models. Any bad field becomes a typed ValidationError naming that field."""
from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic import ValidationError as _PydanticError

from ..dates.calendar import BDC
from ..daycount.conventions import DayCount
from ..errors import ValidationError

# Input sanity bounds: beyond these a number is a typo, not a market, and the engine would return
# internally consistent but meaningless output (e.g. a 1e300 yield prices a bond at 1e-64).
MIN_DATE, MAX_DATE = date(1900, 1, 1), date(2200, 12, 31)
YIELD_RANGE = (-1.0, 10.0)  # -100% (exclusive) to 1000%, as decimals
MAX_PRICE = 10_000.0  # per 100 face


def _key(v: str) -> str:
    """Case, spaces, slashes, hyphens and underscores do not matter: '30/360' == '30_360' == ' 30 / 360 '."""
    return re.sub(r"[^A-Z0-9]", "", v.upper())


# Market spellings of the supported conventions. Only unambiguous ones: a bare 'ACT/ACT' is rejected with a hint
# (it could be ISDA, ICMA or India), because guessing would price silently on the wrong convention.
_DAY_COUNT_ALIASES: dict[str, str] = {
    **{_key(m.value): m.value for m in DayCount},
    **dict.fromkeys(("30360", "30360US", "30U360", "30360BONDBASIS", "30360BB", "30360USA"), "THIRTY_360_US"),
    **dict.fromkeys(("30E360", "30360E", "30360EU", "30360EUROPEAN", "30360ISMA"), "THIRTY_E_360"),
    **dict.fromkeys(("ACTUAL360", "ACT360FIXED"), "ACT_360"),
    **dict.fromkeys(("ACT365", "ACT365FIXED", "ACTUAL365", "ACTUAL365F", "ACTUAL365FIXED"), "ACT_365F"),
    **dict.fromkeys(("ACTUALACTUALISDA", "ACTACTHISTORICAL"), "ACT_ACT_ISDA"),
    **dict.fromkeys(("ACTACTISMA", "ACTUALACTUALICMA", "ACTUALACTUALISMA"), "ACT_ACT_ICMA"),
    "ACTUALACTUALINDIA": "ACT_ACT_INDIA",
}
_BDC_ALIASES: dict[str, str] = {
    **{_key(m.value): m.value for m in BDC},
    "MODFOLLOWING": "MODIFIED_FOLLOWING",
    "MODPRECEDING": "MODIFIED_PRECEDING",
}
_CALENDAR_ALIASES: dict[str, str] = {
    **dict.fromkeys(("IN", "INDIA", "MUMBAI", "NSE", "BSE"), "IN"),
    **dict.fromkeys(("WEEKENDS", "WEEKEND", "WEEKENDSONLY", "WEEKENDONLY"), "WEEKENDS"),
    **dict.fromkeys(("NONE", "NULL", "NOHOLIDAYS"), "NONE"),
}


def _alias(v: Any, table: dict[str, str]) -> Any:
    """Map a market spelling to the canonical name; anything unknown goes on to the strict validator unchanged."""
    return table.get(_key(v), v) if isinstance(v, str) else v


class StubType(StrEnum):
    SHORT_FIRST = "SHORT_FIRST"
    LONG_FIRST = "LONG_FIRST"


class AmortStep(BaseModel):
    """Principal repaid on a coupon date, as a fraction of the original face."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    date: date
    fraction: float = Field(gt=0.0, lt=1.0, allow_inf_nan=False)


class TermSheet(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=64)
    face: float = Field(default=100.0, gt=0.0, allow_inf_nan=False)
    issue_date: date
    maturity: date
    coupon_rate: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    frequency: Literal[1, 2, 4, 12] = 2
    day_count: DayCount = DayCount.ACT_ACT_ICMA
    calendar: str = "WEEKENDS"
    bdc: BDC = BDC.FOLLOWING
    maturity_bdc: BDC | None = None
    eom: bool = False
    record_date_days: int | None = Field(default=None, ge=1, le=31)
    stub: StubType = StubType.SHORT_FIRST
    amortization: tuple[AmortStep, ...] | None = None

    @field_validator("day_count", mode="before")
    @classmethod
    def _day_count_spelling(cls, v: Any) -> Any:
        if isinstance(v, str) and _key(v) in ("ACTACT", "ACTUALACTUAL"):
            raise ValueError("day count 'ACT/ACT' is ambiguous: use ACT_ACT_ICMA, ACT_ACT_ISDA or ACT_ACT_INDIA")
        return _alias(v, _DAY_COUNT_ALIASES)

    @field_validator("bdc", "maturity_bdc", mode="before")
    @classmethod
    def _bdc_spelling(cls, v: Any) -> Any:
        return _alias(v, _BDC_ALIASES)

    @field_validator("calendar")
    @classmethod
    def _calendar_known(cls, v: str) -> str:
        canon = _CALENDAR_ALIASES.get(_key(v))
        if canon is None:
            raise ValueError("calendar must be NONE, WEEKENDS or IN (aliases: INDIA, MUMBAI, NSE)")
        return canon

    @model_validator(mode="after")
    def _dates_and_amortization(self) -> "TermSheet":
        for name, d in (("issue_date", self.issue_date), ("maturity", self.maturity)):
            if not (MIN_DATE <= d <= MAX_DATE):
                raise ValueError(f"{name} {d} is outside the supported range {MIN_DATE}..{MAX_DATE}")
        if self.maturity <= self.issue_date:
            raise ValueError("maturity must be after issue_date")
        if self.amortization:
            prev = self.issue_date
            total = 0.0
            for step in self.amortization:
                if not (self.issue_date < step.date < self.maturity):
                    raise ValueError("amortization dates must lie strictly between issue and maturity")
                if step.date <= prev:
                    raise ValueError("amortization dates must be strictly increasing")
                prev = step.date
                total += step.fraction
            if total >= 1.0:
                raise ValueError("amortization fractions must sum to less than 1 (maturity repays the rest)")
        return self

    @property
    def effective_maturity_bdc(self) -> BDC:
        return self.maturity_bdc or self.bdc


class Quote(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    type: Literal["yield", "clean_price", "dirty_price", "z_spread"]
    value: float = Field(allow_inf_nan=False)

    @model_validator(mode="after")
    def _sane(self) -> "Quote":
        lo, hi = YIELD_RANGE
        if self.type in ("yield", "z_spread") and not (lo < self.value <= hi):
            raise ValueError(f"{self.type} {self.value} is outside ({lo}, {hi}] (decimal, e.g. 0.07 = 7%)")
        if self.type in ("clean_price", "dirty_price") and not (0.0 < self.value <= MAX_PRICE):
            raise ValueError(f"{self.type} {self.value} is outside (0, {MAX_PRICE}] per 100 face")
        return self


def _describe(err: _PydanticError, context: str) -> str:
    parts = []
    for e in err.errors():
        loc = ".".join(str(x) for x in e["loc"]) or "<root>"
        parts.append(f"{loc}: {e['msg']}")
    return f"{context}: " + "; ".join(parts)


def parse_termsheet(raw: dict[str, Any]) -> TermSheet:
    if not isinstance(raw, dict):
        raise ValidationError(f"invalid term sheet: expected an object, got {type(raw).__name__}")
    try:
        return TermSheet.model_validate(raw)
    except _PydanticError as exc:
        raise ValidationError(_describe(exc, f"invalid term sheet {raw.get('id', '?')!r}")) from exc


def parse_quote(raw: dict[str, Any]) -> Quote:
    if not isinstance(raw, dict):
        raise ValidationError(f"invalid quote: expected an object, got {type(raw).__name__}")
    try:
        return Quote.model_validate(raw)
    except _PydanticError as exc:
        raise ValidationError(_describe(exc, "invalid quote")) from exc

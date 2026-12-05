"""Reference (scalar) engine: one bond, one quote -> a full, validated PriceResult.

This is the correctness oracle for the vectorised engine (invariant I11).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date

from ..core import (
    RiskMeasures,
    ZeroCurve,
    compile_cashflows,
    dirty_from_yield,
    price_on_curve,
    risk_measures,
    ytm_from_dirty,
    z_spread,
)
from ..core.pricing import require_positive_price
from ..errors import ValidationError
from ..models import Quote, TermSheet
from ..schedule import calendar_warnings


@dataclass(frozen=True, slots=True)
class PriceResult:
    bond_id: str
    settlement: date
    clean: float
    dirty: float
    accrued: float
    ytm: float
    macaulay_duration: float
    modified_duration: float
    convexity: float
    dv01: float
    yield_elasticity: float
    z_spread: float | None = None
    warnings: tuple[str, ...] = ()
    # Prices above are per 100 of face OUTSTANDING. The amounts below are cash for the holding:
    # price/100 x face x outstanding fraction (an amortising bond has repaid part of its face).
    face: float = 100.0
    outstanding_pct: float = 100.0
    settlement_amount: float = 0.0  # what the buyer pays: dirty
    accrued_amount: float = 0.0  # e.g. holiday data not verified for a year the bond pays in

    def as_dict(self) -> dict:
        d = asdict(self)
        d["settlement"] = self.settlement.isoformat()
        d["warnings"] = list(self.warnings)
        return d


def _warnings(ts: TermSheet, settlement: date, clean: float, y: float) -> tuple[str, ...]:
    out = list(calendar_warnings(ts, settlement))
    if clean < 0.0:
        out.append(f"clean price {clean:.4f} is negative: accrued exceeds the dirty price at yield {y:.4%}, "
                   "so the yield is implausibly high for this bond")
    return tuple(out)


def price_bond(
    ts: TermSheet,
    settlement: date,
    quote: Quote,
    curve: ZeroCurve | None = None,
    basis: str = "scheduled",
) -> PriceResult:
    block = compile_cashflows(ts, settlement, basis)  # type: ignore[arg-type]
    t, v = quote.type, quote.value
    if t == "yield":
        y = v
        dirty = dirty_from_yield(block, y)
    elif t == "clean_price":
        dirty = require_positive_price(v + block.accrued)
        y = ytm_from_dirty(block, dirty)
    elif t == "dirty_price":
        dirty = require_positive_price(v)
        y = ytm_from_dirty(block, dirty)
    elif t == "z_spread":
        if curve is None:
            raise ValidationError("a z_spread quote needs a zero curve")
        dirty = price_on_curve(block, curve, v)
        y = ytm_from_dirty(block, dirty)
    else:  # pragma: no cover - guarded by the Quote model
        raise ValidationError(f"unknown quote type {t!r}")
    rm: RiskMeasures = risk_measures(block, y)
    zs = z_spread(block, curve, dirty) if curve is not None else None
    return PriceResult(
        bond_id=ts.id, settlement=settlement, clean=dirty - block.accrued, dirty=dirty,
        accrued=block.accrued, ytm=y, macaulay_duration=rm.macaulay_duration,
        modified_duration=rm.modified_duration, convexity=rm.convexity, dv01=rm.dv01,
        yield_elasticity=rm.yield_elasticity, z_spread=zs, warnings=_warnings(ts, settlement, dirty - block.accrued, y),
        face=ts.face, outstanding_pct=block.outstanding,
        settlement_amount=dirty / 100.0 * ts.face * block.outstanding / 100.0,
        accrued_amount=block.accrued / 100.0 * ts.face * block.outstanding / 100.0,
    )

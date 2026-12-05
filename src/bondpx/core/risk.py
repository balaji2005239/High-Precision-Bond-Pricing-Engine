"""Interest-rate risk measures, all analytic (checked against finite differences in tests)."""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..errors import PricingError
from ._num import safe_exp
from .compile import CashflowBlock
from .pricing import _check_yield


@dataclass(frozen=True, slots=True)
class RiskMeasures:
    macaulay_duration: float  # years
    modified_duration: float  # years
    convexity: float  # years^2
    dv01: float  # price change per 1bp, per 100 outstanding
    yield_elasticity: float  # d ln P / d ln y = -D_mod * y


def risk_measures(block: CashflowBlock, y: float) -> RiskMeasures:
    base = _check_yield(block, y)
    f = block.freq
    log_base = math.log(base)
    pvs = [c * safe_exp(-e * log_base) if c else 0.0 for c, e in zip(block.cf.tolist(), block.exponents.tolist())]
    ts = [e / f for e in block.exponents.tolist()]
    dirty = math.fsum(pvs)
    if not math.isfinite(dirty) or dirty <= 0.0:
        raise PricingError(f"risk measures are undefined at yield {y} (price {dirty})")
    mac = math.fsum(t * pv for t, pv in zip(ts, pvs)) / dirty
    mod = mac / base
    conv = math.fsum(t * (t + 1.0 / f) * pv for t, pv in zip(ts, pvs)) / (dirty * base * base)
    return RiskMeasures(mac, mod, conv, mod * dirty * 1e-4, -mod * y)

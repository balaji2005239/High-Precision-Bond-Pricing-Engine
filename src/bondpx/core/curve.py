"""Zero curve (continuous compounding, ACT/365F time) and Z-spread solver."""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..errors import PricingError, ValidationError
from ._num import safe_exp
from .compile import CashflowBlock
from .solver import solve_decreasing


@dataclass(frozen=True)
class ZeroCurve:
    tenors: tuple[float, ...]  # years, strictly increasing, > 0
    rates: tuple[float, ...]  # continuously compounded zero rates

    def __post_init__(self) -> None:
        if len(self.tenors) != len(self.rates) or len(self.tenors) == 0:
            raise ValidationError("curve needs equal, non-empty tenor and rate lists")
        if any(not math.isfinite(x) for x in (*self.tenors, *self.rates)):
            raise ValidationError("curve contains NaN or infinity")
        if any(t <= 0.0 for t in self.tenors):
            raise ValidationError("curve tenors must be positive")
        if any(b <= a for a, b in zip(self.tenors, self.tenors[1:])):
            raise ValidationError("curve tenors must be strictly increasing (no duplicates)")

    def zero_rate(self, t: float) -> float:
        """Linear in z*t between pillars (piecewise-flat forwards); flat beyond the ends."""
        ts, zs = self.tenors, self.rates
        if t <= ts[0]:
            return zs[0]
        if t >= ts[-1]:
            return zs[-1]
        i = int(np.searchsorted(ts, t, side="right")) - 1
        w = (t - ts[i]) / (ts[i + 1] - ts[i])
        zt = (1 - w) * zs[i] * ts[i] + w * zs[i + 1] * ts[i + 1]
        return zt / t

    def discount_factor(self, t: float, spread: float = 0.0) -> float:
        return math.exp(-(self.zero_rate(t) + spread) * t) if t > 0 else 1.0


def price_on_curve(block: CashflowBlock, curve: ZeroCurve, spread: float = 0.0) -> float:
    return math.fsum(c * curve.discount_factor(t, spread) for c, t in zip(block.cf.tolist(), block.years.tolist()))


def z_spread(block: CashflowBlock, curve: ZeroCurve, dirty: float) -> float:
    """Constant continuously-compounded spread s with sum CF*exp(-(z+s)t) == dirty."""
    if not math.isfinite(dirty) or dirty <= 0.0:
        raise PricingError(f"price must be positive and finite, got {dirty!r}")
    cf, yrs = block.cf.tolist(), block.years.tolist()
    base_dfs = [curve.discount_factor(t) for t in yrs]
    floor = math.fsum(c for c, t in zip(cf, yrs) if t == 0.0)
    if dirty <= floor:
        raise PricingError(f"price {dirty} is at or below the minimum attainable price {floor}")

    def fn(s: float) -> tuple[float, float]:
        terms = [c * d * safe_exp(-s * t) if c else 0.0 for c, d, t in zip(cf, base_dfs, yrs)]
        return math.fsum(terms), math.fsum(-t * x for t, x in zip(yrs, terms) if x)

    hi = 1.0
    while fn(hi)[0] > dirty:
        hi *= 2.0
        if hi > 1e4:
            raise PricingError("price implies an unrepresentable spread")
    return solve_decreasing(fn, dirty, -50.0, hi, 0.0)

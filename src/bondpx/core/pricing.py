"""Price <-> yield on a compiled cash-flow block (street convention, compounding ``freq``)."""
from __future__ import annotations

import math

from ..errors import PricingError, ValidationError
from ._num import safe_exp
from .compile import CashflowBlock


def _check_yield(block: CashflowBlock, y: float) -> float:
    if not math.isfinite(y):
        raise ValidationError(f"yield must be finite, got {y!r}")
    base = 1.0 + y / block.freq
    if base <= 0.0:
        raise ValidationError(f"yield {y} is at or below the compounding limit -{block.freq}")
    return base


def dirty_from_yield(block: CashflowBlock, y: float) -> float:
    base = _check_yield(block, y)
    log_base = math.log(base)
    price = math.fsum(c * safe_exp(-e * log_base) for c, e in zip(block.cf.tolist(), block.exponents.tolist()) if c)
    if not math.isfinite(price):
        raise PricingError(f"price overflows double precision at yield {y} (too close to the compounding limit)")
    return price


def dirty_and_slope(block: CashflowBlock, y: float) -> tuple[float, float]:
    """Dirty price and dP/dy. May return (inf, -inf) near the compounding limit: solver use only."""
    base = _check_yield(block, y)
    log_base = math.log(base)
    f = block.freq
    cf, ex = block.cf.tolist(), block.exponents.tolist()
    price = math.fsum(c * safe_exp(-e * log_base) for c, e in zip(cf, ex) if c)
    slope = math.fsum(-c * (e / f) * safe_exp(-(e + 1.0) * log_base) for c, e in zip(cf, ex) if c and e)
    return price, slope


def clean_from_yield(block: CashflowBlock, y: float) -> float:
    return dirty_from_yield(block, y) - block.accrued


def dirty_to_clean(block: CashflowBlock, dirty: float) -> float:
    return dirty - block.accrued


def clean_to_dirty(block: CashflowBlock, clean: float) -> float:
    return clean + block.accrued


def max_attainable_price_floor(block: CashflowBlock) -> float:
    """Infimum of the price as y -> infinity (flows with exponent 0 never decay)."""
    return math.fsum(c for c, e in zip(block.cf.tolist(), block.exponents.tolist()) if e == 0.0)


def require_positive_price(price: float) -> float:
    if not math.isfinite(price) or price <= 0.0:
        raise PricingError(f"price must be positive and finite, got {price!r}")
    return price

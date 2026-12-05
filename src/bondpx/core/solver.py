"""Root finding for yield and spread.

For positive cash flows the price is a strictly decreasing, convex function of the yield, so a
Newton step from any starting point lands at or to the left of the root and then converges
monotonically. A bracket plus bisection fallback guards the edge cases (huge slopes near the
compounding limit, extreme prices).
"""
from __future__ import annotations

import math
from collections.abc import Callable

from ..errors import ConvergenceError, PricingError
from .compile import CashflowBlock
from .pricing import dirty_and_slope, max_attainable_price_floor, require_positive_price

_EPS = 2.220446049250313e-16
RESIDUAL_RTOL = 1e-8  # accepted |price error| relative to the target when stopping on step size
Y_HI_MAX = 1.0e12  # beyond this a price is below double-precision resolution of the yield


def solve_decreasing(
    fn: Callable[[float], tuple[float, float]],
    target: float,
    lo: float,
    hi: float,
    x0: float,
    *,
    tol_x: float = 4 * _EPS,
    tol_f: float = 1e-12,
    max_iter: int = 200,
) -> float:
    """Solve fn(x)[0] == target for strictly decreasing fn on (lo, hi); fn returns (value, slope).

    Stops on a tiny residual, or on step/bracket collapse at floating-point resolution of x (where
    the slope can be huge, e.g. near the compounding limit). A stop on resolution is only accepted
    if the point really reprices; otherwise a ConvergenceError is raised.
    """

    def accept(x: float) -> float:
        resid = abs(fn(x)[0] - target)
        if resid > RESIDUAL_RTOL * max(1.0, abs(target)):
            raise ConvergenceError(
                f"solver stalled at x={x!r} with residual {resid:.3e}; target {target!r} "
                "is outside the representable range"
            )
        return x

    x = min(max(x0, lo), hi)
    for _ in range(max_iter):
        value, slope = fn(x)
        g = value - target
        if abs(g) <= tol_f * max(1.0, abs(target)):
            return x
        if g > 0.0:  # root is to the right
            lo = x
        else:
            hi = x
        step_ok = slope < 0.0 and math.isfinite(slope)
        if step_ok and value > 0.0 and target > 0.0:
            # Newton on ln(price): ln P is also convex and decreasing but far closer to linear, so a
            # start on the steep left side (price 1e40) converges in a few steps instead of hundreds.
            x_new = x - math.log(value / target) * value / slope
        else:
            x_new = x - g / slope if step_ok else math.nan
        if not (lo < x_new < hi):  # outside the bracket: bisect
            x_new = 0.5 * (lo + hi)
        scale = max(1.0, abs(x))
        if abs(x_new - x) <= tol_x * scale or hi - lo <= tol_x * scale:
            return accept(x_new)
        x = x_new
    raise ConvergenceError(f"solver did not converge in {max_iter} iterations (x={x!r}, target={target!r})")


def ytm_from_dirty(block: CashflowBlock, dirty: float) -> float:
    """Yield (annual, compounded ``block.freq`` times a year) that reproduces ``dirty``."""
    require_positive_price(dirty)
    if block.cf.size == 0:
        raise PricingError("no future cash flows")
    floor = max_attainable_price_floor(block)
    if dirty <= floor:
        raise PricingError(f"price {dirty} is at or below the minimum attainable price {floor}")
    f = block.freq
    lo = -f + f * 1e-15  # 1 + y/f may be as small as ~1e-15 before double precision runs out
    if dirty_and_slope(block, lo)[0] < dirty:
        raise PricingError(
            f"price {dirty} is above the maximum representable price {dirty_and_slope(block, lo)[0]:.6g} "
            "(the implied yield is at the compounding limit)"
        )
    total = float(block.cf.sum())
    mean_t = float((block.cf * block.exponents).sum() / total) / f if total else 1.0
    # Current-yield style starting guess in log space (no overflow), clipped into the bracket.
    log_ratio = math.log(total / dirty) if total > 0 else 0.0
    x0 = math.expm1(min(log_ratio / max(mean_t, 1e-3), 50.0)) * f if total > 0 else 0.05
    hi = 1.0
    while dirty_and_slope(block, hi)[0] > dirty:
        hi *= 2.0
        if hi > Y_HI_MAX:
            raise PricingError(f"price {dirty} implies a yield above {Y_HI_MAX}")
    return solve_decreasing(lambda y: dirty_and_slope(block, y), dirty, lo, hi, x0)

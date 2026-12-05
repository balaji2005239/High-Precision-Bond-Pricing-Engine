"""Price elasticity of demand from RFQ (request-for-quote) data.

Constant-elasticity model  ln Q = a + e * ln P + noise,  fitted by ordinary least squares.
``e`` is the price elasticity of demand (typically negative); |e| > 1 is elastic, so a price cut
raises revenue P*Q. The fit reports a 95% confidence interval from the OLS standard error.

Data here is SYNTHETIC and seeded (``synthetic_rfq``): the test-suite checks that the estimator
recovers a known elasticity within its own interval, which is the only honest claim available
without real order-flow data.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..errors import ValidationError

_T975 = {1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262,
         10: 2.228, 15: 2.131, 20: 2.086, 30: 2.042, 60: 2.000, 120: 1.980}


def _t975(df: int) -> float:
    if df >= 120:
        return 1.96
    keys = sorted(_T975)
    for lo, hi in zip(keys, keys[1:]):
        if lo <= df <= hi:  # linear interpolation in 1/df is accurate enough for a CI half-width
            w = (1 / df - 1 / hi) / (1 / lo - 1 / hi)
            return _T975[hi] + w * (_T975[lo] - _T975[hi])
    return _T975[1]


@dataclass(frozen=True)
class ElasticityFit:
    elasticity: float
    intercept: float
    std_err: float
    ci95: tuple[float, float]
    r_squared: float
    n: int

    @property
    def is_elastic(self) -> bool:
        return abs(self.elasticity) > 1.0

    def revenue_change_pct(self, price_change_pct: float) -> float:
        """Predicted % change in revenue P*Q for a given % price change (exact under the model)."""
        k = 1.0 + price_change_pct / 100.0
        if k <= 0:
            raise ValidationError("price change of -100% or worse is not meaningful")
        return (k ** (1.0 + self.elasticity) - 1.0) * 100.0


def estimate_elasticity(prices, quantities) -> ElasticityFit:
    p = np.asarray(prices, dtype=np.float64)
    q = np.asarray(quantities, dtype=np.float64)
    if p.shape != q.shape or p.ndim != 1:
        raise ValidationError("prices and quantities must be 1-D arrays of equal length")
    if len(p) < 3:
        raise ValidationError("need at least 3 observations to estimate an elasticity")
    if not (np.isfinite(p).all() and np.isfinite(q).all()):
        raise ValidationError("NaN or infinite value in RFQ data")
    if (p <= 0).any() or (q <= 0).any():
        raise ValidationError("prices and quantities must be strictly positive (log-log model)")
    x, y = np.log(p), np.log(q)
    sxx = float(((x - x.mean()) ** 2).sum())
    if sxx < 1e-18:
        raise ValidationError("no price variation in the data: elasticity is not identified")
    e = float(((x - x.mean()) * (y - y.mean())).sum() / sxx)
    a = float(y.mean() - e * x.mean())
    resid = y - (a + e * x)
    n = len(p)
    sse = float((resid ** 2).sum())
    se = math.sqrt(sse / (n - 2) / sxx)
    sst = float(((y - y.mean()) ** 2).sum())
    half = _t975(n - 2) * se
    return ElasticityFit(e, a, se, (e - half, e + half), 1.0 - sse / sst if sst > 0 else 1.0, n)


def synthetic_rfq(seed: int, n: int = 500, true_elasticity: float = -1.8,
                  base_price: float = 100.0, base_qty: float = 1000.0, price_sd: float = 0.03,
                  noise_sd: float = 0.25) -> tuple[np.ndarray, np.ndarray]:
    """Seeded RFQ sample: log-normal quoted prices around par, constant-elasticity demand, log noise."""
    rng = np.random.default_rng(seed)
    p = base_price * np.exp(rng.normal(0.0, price_sd, n))
    q = base_qty * (p / base_price) ** true_elasticity * np.exp(rng.normal(0.0, noise_sd, n))
    return p, q


def expected_r_squared(true_elasticity: float, log_price_sd: float, noise_sd: float) -> float:
    """R^2 the data-generating process itself allows: signal / (signal + noise) variance.

    With RFQ prices that stay within a few percent of par, log-price barely moves while demand is
    noisy, so R^2 is small *by construction* even when the slope is estimated well. The slope's
    precision is what matters (its standard error is noise_sd / (log_price_sd * sqrt(n))), and that
    is what the confidence interval reports.
    """
    signal = (true_elasticity * log_price_sd) ** 2
    return signal / (signal + noise_sd**2)


def engine_rfq(
    ts,
    settlement,
    seed: int,
    n: int = 500,
    true_elasticity: float = -1.8,
    yield_sd: float = 0.0060,
    base_yield: float = 0.07,
    base_qty: float = 1000.0,
    noise_sd: float = 0.25,
) -> tuple[np.ndarray, np.ndarray, float]:
    """Synthetic RFQs whose quoted prices come from the pricing engine.

    Each RFQ quotes the bond at its own yield (base +/- yield_sd); the clean price is computed by
    the batch engine for the given term sheet, and demand responds to that price with constant
    elasticity. Returns (prices, quantities, sd of log price) so the fit can be compared with
    ``expected_r_squared``. Still synthetic: no real order flow is claimed.
    """
    from ..engines import (  # local import: engines depend on core, not on this package
        BatchBook,
        clean_from_yields,
    )

    rng = np.random.default_rng(seed)
    y = base_yield + rng.normal(0.0, yield_sd, n)
    book = BatchBook.from_terms([ts] * n, settlement, "scheduled")
    p = clean_from_yields(book, y)
    p0 = float(clean_from_yields(BatchBook.from_terms([ts], settlement, "scheduled"), np.array([base_yield]))[0])
    q = base_qty * (p / p0) ** true_elasticity * np.exp(rng.normal(0.0, noise_sd, n))
    return p, q, float(np.std(np.log(p)))

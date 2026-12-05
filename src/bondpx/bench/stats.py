"""Timing statistics for the benchmarks: repeated trials, median, seeded bootstrap 95% intervals.

Throughput is reported as the median over repeated trials (robust to a stray slow run), with a
95% percentile-bootstrap interval for that median. A speedup is a ratio of two medians; its
interval resamples both sides independently. The bootstrap is seeded, so a report is reproducible
given the same timings. Each measurement is preceded by one untimed warm-up call.
"""
from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

_BOOT = 4000


def trials(fn: Callable[[], object], reps: int, setup: Callable[[], object] | None = None) -> np.ndarray:
    """Seconds per call over ``reps`` timed calls, after one untimed warm-up. ``setup`` runs untimed
    before every call (e.g. clearing caches so each trial does the full work)."""
    if setup is not None:
        setup()
    fn()
    out = np.empty(reps)
    for i in range(reps):
        if setup is not None:
            setup()
        t = time.perf_counter()
        fn()
        out[i] = time.perf_counter() - t
    return out


def _boot_medians(x: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    idx = rng.integers(0, len(x), size=(_BOOT, len(x)))
    return np.median(x[idx], axis=1)


def rate_summary(n: int, seconds: np.ndarray, seed: int = 0) -> dict:
    """Items per second: median over trials, bootstrap 95% CI of the median, spread."""
    r = n / np.asarray(seconds, dtype=float)
    b = _boot_medians(r, np.random.default_rng(seed))
    return {
        "median": round(float(np.median(r))),
        "ci95": [round(float(np.percentile(b, 2.5))), round(float(np.percentile(b, 97.5)))],
        "trials": int(len(r)),
        "cv_pct": round(float(np.std(r) / np.mean(r) * 100), 1),
    }


def speedup_summary(slow_seconds: np.ndarray, fast_seconds: np.ndarray, seed: int = 0) -> dict:
    """median(slow) / median(fast) with a bootstrap 95% CI (both sides resampled independently)."""
    rng = np.random.default_rng(seed)
    a, b = np.asarray(slow_seconds, float), np.asarray(fast_seconds, float)
    ratio = _boot_medians(a, rng) / _boot_medians(b, rng)
    return {
        "median": round(float(np.median(a) / np.median(b)), 2),
        "ci95": [round(float(np.percentile(ratio, 2.5)), 2), round(float(np.percentile(ratio, 97.5)), 2)],
    }

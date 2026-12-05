"""Market-data tick replay with incremental repricing.

A tick is (bond index, new yield). Only the ticked bonds' rows are repriced, from pre-compiled
cash-flow arrays trimmed to their length bucket; dates and calendars are never touched on the hot
path. Within a batch, ticks apply in order: if a bond ticks twice, its LAST tick wins (made
explicit, not left to numpy's unspecified order for repeated indices), so replaying the same stream
in any batching gives byte-identical state.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..errors import PricingError, ValidationError
from ..models.termsheet import YIELD_RANGE
from .batch import BatchBook

# exp(690) is about 1e299: with cash flows below 1e6 per 100 and at most a few thousand flows the sum stays
# finite. A row whose largest exponent exceeds it is refused before exp() can overflow.
_EXP_SAFE = 690.0


@dataclass
class TickReplay:
    book: BatchBook
    yields: np.ndarray
    clean: np.ndarray
    width: np.ndarray  # per row: the width of its length bucket (BatchBook.buckets)

    @classmethod
    def start(cls, book: BatchBook, yields: np.ndarray) -> "TickReplay":
        from .batch import clean_from_yields

        y = np.array(yields, dtype=np.float64)
        width = np.zeros(len(book), dtype=np.int64)
        for ix, w in book.buckets:
            width[ix] = w
        return cls(book, y, clean_from_yields(book, y), width)

    def apply(self, idx: np.ndarray, new_yields: np.ndarray) -> np.ndarray:
        """Apply a batch of ticks in order; returns each tick's clean price (same order as the input)."""
        idx = np.asarray(idx, dtype=np.int64)
        ny = np.asarray(new_yields, dtype=np.float64)
        b = self.book
        if idx.shape == (1,) and ny.shape == (1,):
            return self._apply_one(int(idx[0]), ny)
        if idx.shape != ny.shape or idx.ndim != 1:
            raise ValidationError("tick indices and yields must be 1-D arrays of equal length")
        if len(idx) and (idx.min() < 0 or idx.max() >= len(b)):
            raise ValidationError(f"tick bond index out of range 0..{len(b) - 1}")
        f = b.freq[idx]
        base = 1.0 + ny / f
        _check_tick_yields(ny, base)
        # Each row is summed at its bucket's width, exactly as the batch kernel does, so a bond's
        # price never depends on which other bonds share the batch: replay == full reprice, bit for bit.
        lb = np.log(base)
        ws = self.width[idx]
        dirty = np.empty(len(idx))
        for w in np.unique(ws):
            sel = np.flatnonzero(ws == w)
            rows = idx[sel]
            with np.errstate(over="ignore"):
                dirty[sel] = (b.cf[rows, :w] * np.exp(-b.exp[rows, :w] * lb[sel][:, None])).sum(axis=1)
        _check_finite(dirty, idx, b)
        clean = dirty - b.accrued[idx]
        # Last tick per bond wins, explicitly: positions of the final occurrence of each index.
        rev = idx[::-1]
        _, first_in_rev = np.unique(rev, return_index=True)
        keep = len(idx) - 1 - first_in_rev
        self.yields[idx[keep]] = ny[keep]
        self.clean[idx[keep]] = clean[keep]
        return clean

    def _apply_one(self, i: int, ny: np.ndarray) -> np.ndarray:
        """Single-tick fast path: same arithmetic as the batch path on the same row width (so the
        result is bit-identical), without the grouping and de-duplication a batch needs. Checks are
        plain-Python scalar tests (numpy calls on one-element arrays cost microseconds), and overflow
        is detected BEFORE exponentiating, so no floating-point warning or errstate is needed."""
        b = self.book
        if not 0 <= i < len(b):
            raise ValidationError(f"tick bond index out of range 0..{len(b) - 1}")
        y = float(ny[0])
        base = 1.0 + ny / b.freq[i]
        lo, hi = YIELD_RANGE
        if not (math.isfinite(y) and base[0] > 0.0):
            raise PricingError("tick yield not finite or at/below the compounding limit")
        if not lo < y <= hi:
            raise ValidationError(f"tick yield outside ({lo}, {hi}] (decimal, e.g. 0.07 = 7%)")
        w = int(self.width[i])
        arg = -b.exp[i:i + 1, :w] * np.log(base)[:, None]
        if w and float(arg.max()) > _EXP_SAFE:
            raise PricingError(f"tick price overflows for bond {b.ids[i]!r} (too close to the compounding limit)")
        dirty = (b.cf[i:i + 1, :w] * np.exp(arg)).sum(axis=1)
        clean = dirty - b.accrued[i]
        self.yields[i] = y
        self.clean[i] = clean[0]
        return clean


def _check_tick_yields(ny: np.ndarray, base: np.ndarray) -> None:
    """Same input contract as a yield quote (models.termsheet.YIELD_RANGE), checked before any state changes."""
    lo, hi = YIELD_RANGE
    if not (np.isfinite(ny).all() and (base > 0).all()):
        raise PricingError("tick yield not finite or at/below the compounding limit")
    if np.any(ny <= lo) or np.any(ny > hi):
        raise ValidationError(f"tick yield outside ({lo}, {hi}] (decimal, e.g. 0.07 = 7%)")


def _check_finite(dirty: np.ndarray, idx: np.ndarray, book: BatchBook) -> None:
    """A tick must never store inf/NaN: refuse the whole batch (state is untouched) instead."""
    if not np.isfinite(dirty).all():
        k = int(np.flatnonzero(~np.isfinite(dirty))[0])
        raise PricingError(f"tick price overflows for bond {book.ids[int(idx[k])]!r} (too close to the compounding limit)")


PATTERNS = ("uniform", "skewed", "bursty")


def tick_stream(n_bonds: int, n_ticks: int, pattern: str = "uniform", seed: int = 1,
                base: float = 0.07, vol: float = 0.004) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Seeded tick stream ``(bond_idx, yield, batch_sizes)`` for one workload pattern.

    * uniform: every bond equally likely, batches of 1,000.
    * skewed: Zipf-distributed activity over a random ranking of bonds (a few hot bonds take most
      ticks, so a batch repeats the same bond many times), batches of 1,000.
    * bursty: mostly quiet batches of 1-20 ticks, with bursts of 5,000-20,000 ticks (10% of batches).
    """
    if pattern not in PATTERNS:
        raise ValidationError(f"unknown tick pattern {pattern!r}; expected one of {PATTERNS}")
    rng = np.random.default_rng(seed)
    if pattern == "skewed":
        ranking = rng.permutation(n_bonds)
        idx = ranking[(rng.zipf(1.2, n_ticks) - 1) % n_bonds]
    else:
        idx = rng.integers(0, n_bonds, n_ticks)
    y = np.clip(base + rng.normal(0.0, vol, n_ticks), 0.001, 0.4)
    if pattern == "bursty":
        sizes = []
        total = 0
        while total < n_ticks:
            s = int(rng.integers(5_000, 20_001)) if rng.random() < 0.1 else int(rng.integers(1, 21))
            s = min(s, n_ticks - total)
            sizes.append(s)
            total += s
        batches = np.array(sizes, dtype=np.int64)
    else:
        batches = np.full(-(-n_ticks // 1000), 1000, dtype=np.int64)
        batches[-1] = n_ticks - 1000 * (len(batches) - 1)
    return idx, y, batches


def synthetic_ticks(n_bonds: int, n_ticks: int, seed: int = 1, base: float = 0.07, vol: float = 0.0004):
    """Backward-compatible uniform stream: (bond_idx, yield)."""
    idx, y, _ = tick_stream(n_bonds, n_ticks, "uniform", seed, base, vol * 10)
    return idx, y

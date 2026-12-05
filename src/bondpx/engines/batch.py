"""Vectorised numpy engine: price / yield for many bonds at once.

Cash flows are padded into an (N, L) matrix (zero flows, zero exponents), so one set of array
operations prices the whole book. Yield solving is a vectorised Newton iteration: for the
convex, strictly decreasing price curve Newton from any start moves monotonically to the root
after at most one step, so a fixed small iteration count suffices; any row that does not reach
the residual tolerance (extreme prices, near the compounding limit) is re-solved by the scalar
solver, so the batch can never return a silently wrong yield (I11).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import Literal

import numpy as np

from ..core import CashflowBlock, compile_cashflows, ytm_from_dirty
from ..core.solver import RESIDUAL_RTOL, Y_HI_MAX
from ..core.vcompile import BYTES_PER_CELL, compile_batch
from ..errors import CapacityError, PricingError, ValidationError
from ..models.termsheet import TermSheet

_MAX_ITER = 40
_BUCKET = 4096  # rows per length bucket
# Padded (N, L) arrays cost N x longest-schedule x 16 bytes. One 100-year monthly bond would make a
# 100k-bond book ~2 GB, so a book over this budget is refused (CapacityError) and must be sliced
# with ``iter_books``, which groups bonds of similar length so short bonds are not padded to long ones.
DEFAULT_MAX_BYTES = 1 << 30


@dataclass(frozen=True)
class BatchBook:
    ids: tuple[str, ...]
    freq: np.ndarray  # (N,)
    cf: np.ndarray  # (N, L)
    exp: np.ndarray  # (N, L)
    accrued: np.ndarray  # (N,)
    blocks: Sequence[CashflowBlock]  # scalar blocks, used only for the solver fallback (may be lazy)
    source_index: np.ndarray | None = None  # row -> position in the input, when bonds were dropped

    @classmethod
    def from_blocks(cls, blocks: Sequence[CashflowBlock], max_bytes: int | None = DEFAULT_MAX_BYTES) -> "BatchBook":
        n = len(blocks)
        width = max((len(b.cf) for b in blocks), default=1)
        if max_bytes is not None and n * width * BYTES_PER_CELL > max_bytes:
            raise CapacityError(
                f"batch of {n} bonds x {width} flows needs {n * width * BYTES_PER_CELL / 2**20:.0f} MiB, over the "
                f"{max_bytes / 2**20:.0f} MiB budget: use engines.iter_books to process it in slices"
            )
        cf = np.zeros((n, width))
        ex = np.zeros((n, width))
        for i, b in enumerate(blocks):
            k = len(b.cf)
            cf[i, :k] = b.cf
            ex[i, :k] = b.exponents
        return cls(
            ids=tuple(b.bond_id for b in blocks),
            freq=np.array([b.freq for b in blocks], dtype=np.float64),
            cf=cf, exp=ex,
            accrued=np.array([b.accrued for b in blocks]),
            blocks=tuple(blocks),
        )

    @classmethod
    def from_terms(
        cls,
        terms: Sequence[TermSheet],
        settlement: date,
        basis: Literal["scheduled", "payment"] = "scheduled",
        on_error: Literal["raise", "skip"] = "raise",
        max_bytes: int | None = DEFAULT_MAX_BYTES,
    ) -> "BatchBook":
        """Compile term sheets straight into the padded arrays (vectorised, see core/vcompile.py).

        A bond that cannot be priced raises its typed error (``on_error="raise"``, the lowest input
        index first) or is dropped (``"skip"``; ``source_index`` then maps rows back to the input).
        """
        cb = compile_batch(terms, settlement, basis, max_bytes=max_bytes)
        keep = np.ones(len(terms), dtype=bool)
        if cb.errors:
            if on_error == "raise":
                raise cb.errors[min(cb.errors)]
            keep[list(cb.errors)] = False
        src = np.flatnonzero(keep)
        kept_terms = [terms[int(i)] for i in src]
        return cls(
            ids=tuple(cb.ids[i] for i in src),
            freq=cb.freq[src], cf=cb.cf[src], exp=cb.exp[src], accrued=cb.accrued[src],
            blocks=_LazyBlocks(kept_terms, settlement, basis),
            source_index=src,
        )

    def select(self, mask: np.ndarray) -> "BatchBook":
        """The sub-book of rows where ``mask`` is true (``source_index`` keeps the original positions)."""
        ix = np.flatnonzero(mask)
        base = self.source_index if self.source_index is not None else np.arange(len(self))
        return BatchBook(
            ids=tuple(self.ids[int(i)] for i in ix), freq=self.freq[ix], cf=self.cf[ix], exp=self.exp[ix],
            accrued=self.accrued[ix], blocks=_SubBlocks(self.blocks, ix), source_index=base[ix],
        )

    def __len__(self) -> int:
        return len(self.ids)

    @cached_property
    def buckets(self) -> tuple[tuple[np.ndarray, int], ...]:
        """Rows sorted by their real length, in groups of ``_BUCKET`` with the group's width.

        A book is padded to its LONGEST schedule; in the 100k benchmark book that is 361 slots for
        an average of 34 real flows, i.e. 91% padding. Every kernel below works group by group on
        ``cf[ix, :width]`` so the padding is never multiplied. Computed once per book.
        """
        n = len(self)
        if n == 0:
            return ()
        last = np.where(self.cf != 0, np.arange(self.cf.shape[1]) + 1, 0).max(axis=1)
        order = np.argsort(last, kind="stable")
        return tuple(
            (order[s:s + _BUCKET], int(last[order[s:s + _BUCKET]].max())) for s in range(0, n, _BUCKET)
        )


class _SubBlocks(Sequence):
    def __init__(self, parent: Sequence[CashflowBlock], ix: np.ndarray) -> None:
        self._parent, self._ix = parent, ix

    def __len__(self) -> int:
        return len(self._ix)

    def __getitem__(self, i):  # type: ignore[override]
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(len(self)))]
        return self._parent[int(self._ix[i])]


class _LazyBlocks(Sequence):
    """Scalar CashflowBlocks built on demand: the fast path never needs them unless a row falls back."""

    def __init__(self, terms: Sequence[TermSheet], settlement: date, basis: str) -> None:
        self._terms, self._settlement, self._basis = terms, settlement, basis

    def __len__(self) -> int:
        return len(self._terms)

    def __getitem__(self, i):  # type: ignore[override]
        if isinstance(i, slice):
            return [self[k] for k in range(*i.indices(len(self)))]
        return compile_cashflows(self._terms[i], self._settlement, self._basis)  # type: ignore[arg-type]


def _dirty(book: BatchBook, log_base: np.ndarray) -> np.ndarray:
    out = np.zeros(len(book))
    with np.errstate(over="ignore"):
        for ix, w in book.buckets:
            out[ix] = (book.cf[ix, :w] * np.exp(-book.exp[ix, :w] * log_base[ix][:, None])).sum(axis=1)
    return out


def _per_bond(book: BatchBook, x: np.ndarray, what: str) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if x.shape != (len(book),):
        raise ValidationError(f"{what} must have one value per bond: shape {x.shape}, book has {len(book)} bonds")
    return x


def dirty_from_yields(book: BatchBook, y: np.ndarray) -> np.ndarray:
    y, base = _check_yields(book, y)
    out = _dirty(book, np.log(base))
    if not np.isfinite(out).all():  # same contract as the scalar engine: never return inf/NaN
        bad = int(np.flatnonzero(~np.isfinite(out))[0])
        raise PricingError(f"price overflows for bond {book.ids[bad]!r} at yield {y[bad]!r} (too close to the compounding limit)")
    return out


def clean_from_yields(book: BatchBook, y: np.ndarray) -> np.ndarray:
    return dirty_from_yields(book, y) - book.accrued


def _newton(cf: np.ndarray, ex: np.ndarray, f: np.ndarray, dirty: np.ndarray) -> np.ndarray:
    lo = -f + f * 1e-9
    total = cf.sum(axis=1)
    mean_t = (cf * ex).sum(axis=1) / np.maximum(total, 1e-300) / f
    with np.errstate(all="ignore"):
        guess = np.expm1(np.clip(np.log(total / dirty) / np.maximum(mean_t, 1e-3), -5.0, 5.0)) * f
        x = np.maximum(np.where(np.isfinite(guess), guess, 0.05), lo + 1e-6)
        for _ in range(_MAX_ITER):
            base = 1.0 + x / f
            w = cf * np.exp(-ex * np.log(base)[:, None])
            price = w.sum(axis=1)
            slope = -(w * ex).sum(axis=1) / (f * base)
            x_new = x - np.log(price / dirty) * price / slope  # Newton on ln(price): see core/solver.py
            x_new = np.where(np.isfinite(x_new), np.maximum(x_new, lo), x)
            done = np.abs(x_new - x) <= 1e-15 * np.maximum(1.0, np.abs(x))
            x = x_new
            if done.all():
                break
    return x


def yields_from_dirty(book: BatchBook, dirty: np.ndarray, *, return_fallbacks: bool = False):
    """Vectorised Newton (rows bucketed by length to avoid padding waste) with scalar fallback.

    Any row that fails the residual check (extreme price, compounding limit) is re-solved by the
    scalar solver, which either returns a verified yield or raises a typed error: never a silent
    wrong answer.
    """
    dirty = _per_bond(book, dirty, "dirty prices")
    n = len(book)
    x = np.empty(n)
    for ix, width in book.buckets:
        x[ix] = _newton(book.cf[ix, :width], book.exp[ix, :width], book.freq[ix], dirty[ix])
    with np.errstate(all="ignore"):
        resid = np.abs(dirty_unchecked(book, x) - dirty)
    # Same acceptance as the scalar solver, including its yield ceiling: at a tiny price the residual
    # test alone would accept an absurd yield (1e-6 -> 2.8e31), which the scalar solver refuses.
    bad = (~np.isfinite(resid) | (resid > RESIDUAL_RTOL * np.maximum(1.0, np.abs(dirty))) | ~(dirty > 0)
           | ~np.isfinite(x) | (x > Y_HI_MAX))
    fallbacks = int(bad.sum())
    for i in np.flatnonzero(bad):
        x[i] = ytm_from_dirty(book.blocks[int(i)], float(dirty[i]))  # typed error propagates
    return (x, fallbacks) if return_fallbacks else x


def dirty_unchecked(book: BatchBook, y: np.ndarray) -> np.ndarray:
    with np.errstate(all="ignore"):
        return _dirty(book, np.log(1.0 + y / book.freq))


def _check_yields(book: BatchBook, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    y = _per_bond(book, y, "yields")
    base = 1.0 + y / book.freq
    if np.any(~np.isfinite(y)) or np.any(base <= 0.0):
        raise PricingError("yield at or below the compounding limit, or not finite")
    return y, base


def modified_durations(book: BatchBook, y: np.ndarray) -> np.ndarray:
    y, base = _check_yields(book, y)
    lb = np.log(base)
    pv = np.zeros(len(book))
    tpv = np.zeros(len(book))
    for ix, w in book.buckets:
        wts = book.cf[ix, :w] * np.exp(-book.exp[ix, :w] * lb[ix][:, None])
        pv[ix] = wts.sum(axis=1)
        tpv[ix] = (wts * book.exp[ix, :w]).sum(axis=1)
    with np.errstate(all="ignore"):
        out = tpv / (book.freq * base * pv)
    if not np.isfinite(out).all():
        bad = int(np.flatnonzero(~np.isfinite(out))[0])
        raise PricingError(f"duration not finite for bond {book.ids[bad]!r} at yield {y[bad]!r}")
    return out


def _width_upper_bound(ts: TermSheet, settlement: date) -> int:
    """Upper bound on the remaining flows of ``ts`` at ``settlement`` (no compilation needed):
    coupon dates in (settlement, maturity] are spaced 12/f months apart, plus a due-but-unpaid coupon
    and a business-day roll past settlement."""
    start = max(settlement, ts.issue_date)
    months = (ts.maturity.year - start.year) * 12 + (ts.maturity.month - start.month)
    return max(0, months) // (12 // ts.frequency) + 3


def iter_books(
    terms: Sequence[TermSheet],
    settlement: date,
    basis: Literal["scheduled", "payment"] = "scheduled",
    max_bytes: int = DEFAULT_MAX_BYTES,
    on_error: Literal["raise", "skip"] = "skip",
):
    """Yield sub-books that each fit in ``max_bytes``, bonds grouped by schedule length.

    Each book's ``source_index`` holds positions in ``terms``, so results map back to the input.
    Bonds are compiled exactly as in ``BatchBook.from_terms``: cash flows, exponents and accrued are
    bit-identical to an unsliced book; prices agree to the last bit or two (row sums over a different
    padding width), checked in tests/test_memory_guard.py. With ``on_error="raise"`` the first
    failing bond in slice order raises.
    """
    if max_bytes < 3 * BYTES_PER_CELL:
        raise CapacityError(f"memory budget of {max_bytes} bytes cannot hold a single bond")
    w = np.array([_width_upper_bound(t, settlement) for t in terms], dtype=np.int64)
    order = np.argsort(w, kind="stable")
    start = 0
    n = len(order)
    while start < n:
        widest = int(w[order[start]])
        if widest * BYTES_PER_CELL > max_bytes:
            raise CapacityError(
                f"bond {terms[int(order[start])].id!r} alone needs {widest * BYTES_PER_CELL} bytes, over the budget"
            )
        stop = start
        while stop < n and (stop - start + 1) * int(w[order[stop]]) * BYTES_PER_CELL <= max_bytes:
            stop += 1
        idx = order[start:stop]
        book = BatchBook.from_terms([terms[int(i)] for i in idx], settlement, basis, on_error, max_bytes=max_bytes)
        local = book.source_index if book.source_index is not None else np.arange(len(book))
        yield BatchBook(
            ids=book.ids, freq=book.freq, cf=book.cf, exp=book.exp, accrued=book.accrued,
            blocks=book.blocks, source_index=idx[local],
        )
        start = stop


def dirty_from_yields_sliced(
    terms: Sequence[TermSheet],
    settlement: date,
    y: np.ndarray,
    basis: Literal["scheduled", "payment"] = "scheduled",
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> tuple[np.ndarray, np.ndarray]:
    """Dirty prices in input order for a book of any size, within ``max_bytes`` per slice.

    Returns (dirty, priced): rows whose bond cannot be compiled are left at 0.0 with priced=False.
    """
    y = np.asarray(y, dtype=np.float64)
    out = np.zeros(len(terms))
    priced = np.zeros(len(terms), dtype=bool)
    for book in iter_books(terms, settlement, basis, max_bytes):
        src = book.source_index
        assert src is not None
        out[src] = dirty_from_yields(book, y[src])
        priced[src] = True
    return out, priced

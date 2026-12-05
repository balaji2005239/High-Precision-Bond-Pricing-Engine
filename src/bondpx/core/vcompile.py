"""Vectorised cash-flow compilation: many bonds at once with numpy integer date arithmetic.

``core.compile`` is the reference implementation and the single source of truth for the maths. This
module reproduces it array-wise for the common case so that setting up a large book is not bound by
Python-level date handling. It is deliberately *conservative*:

* Only bonds it can reproduce exactly take the fast path: no amortisation, SHORT_FIRST stubs and a
  schedule whose dates stay ordered. Anything else, and any bond that would raise, is handed to
  ``compile_cashflows`` unchanged, so typed errors and unusual cases behave identically.
* tests/test_vcompile.py checks every output array against the scalar compiler bond by bond.

Dates are int64 days since 1970-01-01 (civil-calendar algorithms of H. Hinnant, public domain).
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

import numpy as np

from ..dates.calendar import BDC, _load_holidays
from ..daycount.conventions import DayCount
from ..errors import BondPXError, CapacityError
from ..models.termsheet import StubType, TermSheet
from .compile import compile_cashflows

_EPOCH = date(1970, 1, 1).toordinal()
_I = np.int64
_MAX_ROLL = 400  # business-day roll bound (scalar code allows 366)
_MAX_NOTIONAL = 8  # ICMA notional periods beyond the reference period before we defer to scalar code
_CHUNK = 2048
_NEAR_MATURITY_DAYS = 31
_DIM = np.array([31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31], dtype=_I)


def to_days(d: date) -> int:
    return d.toordinal() - _EPOCH


# ----------------------------------------------------------------------------- civil calendar
def _civil_from_days(z: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    z = z + 719468
    era = np.floor_divide(z, 146097)
    doe = z - era * 146097
    yoe = (doe - doe // 1460 + doe // 36524 - doe // 146096) // 365
    y = yoe + era * 400
    doy = doe - (365 * yoe + yoe // 4 - yoe // 100)
    mp = (5 * doy + 2) // 153
    d = doy - (153 * mp + 2) // 5 + 1
    m = np.where(mp < 10, mp + 3, mp - 9)
    return np.where(m <= 2, y + 1, y), m, d


def _days_from_civil(y: np.ndarray, m: np.ndarray, d: np.ndarray) -> np.ndarray:
    y = np.where(m <= 2, y - 1, y)
    era = np.floor_divide(y, 400)
    yoe = y - era * 400
    mp = np.where(m > 2, m - 3, m + 9)
    doy = (153 * mp + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _is_leap(y: np.ndarray) -> np.ndarray:
    return (y % 4 == 0) & ((y % 100 != 0) | (y % 400 == 0))


def _dim(y: np.ndarray, m: np.ndarray) -> np.ndarray:
    return np.where((m == 2) & _is_leap(y), 29, _DIM[m - 1])


def _add_months(days: np.ndarray, months, eom=None) -> np.ndarray:
    """Mirror of dates.arith.add_months, element-wise."""
    y, m, d = _civil_from_days(days)
    total = y * 12 + (m - 1) + months
    ny, nm0 = np.divmod(total, 12)
    nm = nm0 + 1
    dim = _dim(ny, nm)
    day = np.where(d > dim, dim, d)
    if eom is not None:
        day = np.where(eom & (d == _dim(y, m)), dim, day)
    return _days_from_civil(ny, nm, day)


# ----------------------------------------------------------------------------- day counts
class _Bad(Exception):
    """Raised inside a chunk when it cannot be reproduced array-wise; the chunk goes to scalar code."""


def _within(a, b, rs, re, f):
    return (b - a) / (f * (re - rs))


def _icma_vec(d1, d2, rs, re, f):
    m = 12 // f
    if np.any(re - rs <= 0):
        raise _Bad
    case_a = (d2 <= re) & (d1 >= rs)
    prev_start = _add_months(rs, -m)
    b_val = np.where(
        d2 > rs,
        _within(d1, rs, prev_start, rs, f) + _within(rs, d2, rs, re, f),
        _within(d1, d2, prev_start, rs, f),
    )
    res = np.where(case_a, _within(d1, d2, rs, re, f), b_val)
    over = d2 > re
    if over.any():
        head = np.where(d1 >= rs, _within(d1, re, rs, re, f),
                        _within(d1, rs, prev_start, rs, f) + _within(rs, re, rs, re, f))
        total = head.copy()
        active = over.copy()
        out = np.zeros(head.shape)
        for i in range(_MAX_NOTIONAL + 1):
            new_start = _add_months(re, m * i)
            new_end = _add_months(re, m * (i + 1))
            stop = active & (d2 < new_end)
            out = np.where(stop, total + _within(new_start, d2, new_start, new_end, f), out)
            active = active & ~stop
            if not active.any():
                break
            total = np.where(active, total + 1.0 / f, total)
        else:
            raise _Bad
        res = np.where(over, out, res)
    return res


_NON_ADDITIVE = (DayCount.THIRTY_360_US, DayCount.THIRTY_E_360)


def _days360(dc: DayCount, d1, d2):
    """30/360 day count (Bond Basis or 30E), element-wise, signed: no d2 >= d1 requirement."""
    y1, m1, a = _civil_from_days(d1)
    y2, m2, b = _civil_from_days(d2)
    a = np.minimum(a, 30)
    if dc is DayCount.THIRTY_E_360:
        b = np.minimum(b, 30)
    else:
        b = np.where((b == 31) & (a == 30), 30, b)
    return 360 * (y2 - y1) + 30 * (m2 - m1) + (b - a)


def _remaining_vec(dc: DayCount, start, end, frm, rs, re, f):
    """Mirror of compile._remaining: 30/360 measures "period days to end minus period days to frm"."""
    if dc in _NON_ADDITIVE:
        return (_days360(dc, start, end) - _days360(dc, start, frm)) / 360.0
    return _yf_vec(dc, frm, end, rs, re, f)


def _yf_vec(dc: DayCount, d1, d2, rs, re, f):
    """Year fraction, element-wise; ``d2 >= d1`` is required (otherwise defer to scalar code)."""
    if np.any(d2 < d1):
        raise _Bad
    if dc is DayCount.ACT_360:
        out = (d2 - d1) / 360.0
    elif dc is DayCount.ACT_365F:
        out = (d2 - d1) / 365.0
    elif dc in _NON_ADDITIVE:
        out = _days360(dc, d1, d2) / 360.0
    elif dc is DayCount.ACT_ACT_ISDA:
        y1, _, _ = _civil_from_days(d1)
        y2, _, _ = _civil_from_days(d2)
        one = np.ones_like(y1)
        len1 = np.where(_is_leap(y1), 366, 365)
        len2 = np.where(_is_leap(y2), 366, 365)
        same = (d2 - d1) / len1
        ye = _days_from_civil(y1 + 1, one, one)
        ys = _days_from_civil(y2, one, one)
        first = (ye - d1) / len1
        last = (d2 - ys) / len2
        out = np.where(y1 == y2, same, first + (y2 - y1 - 1) + last)
    elif dc is DayCount.ACT_ACT_INDIA:
        y1, _, _ = _civil_from_days(d1)
        y2, _, _ = _civil_from_days(d2)
        if np.any(y2 - y1 > 3):
            raise _Bad
        one = np.ones_like(y1)
        has29 = np.zeros(d1.shape, dtype=bool)
        for k in range(4):
            y = y1 + k
            feb29 = _days_from_civil(y, one * 2, one * 29)
            has29 |= _is_leap(y) & (d1 <= feb29) & (feb29 < d2)
        out = (d2 - d1) / np.where(has29, 366.0, 365.0)
    elif dc is DayCount.ACT_ACT_ICMA:
        out = _icma_vec(d1, d2, rs, re, f)
    else:  # pragma: no cover
        raise _Bad
    return np.where(d1 == d2, 0.0, out)


# ----------------------------------------------------------------------------- calendars
_BDC_CODE = {BDC.UNADJUSTED: 0, BDC.FOLLOWING: 1, BDC.PRECEDING: 2, BDC.MODIFIED_FOLLOWING: 3, BDC.MODIFIED_PRECEDING: 4}
_CAL_CODE = {"NONE": 0, "WEEKENDS": 1, "IN": 2}
_HOLIDAYS = np.array(sorted(to_days(d) for d in _load_holidays("IN")), dtype=_I)


def _is_bd(days: np.ndarray, cal: np.ndarray) -> np.ndarray:
    weekend = (days + 3) % 7 >= 5  # Monday = 0
    hol = np.isin(days, _HOLIDAYS)
    return np.where(cal == 0, True, np.where(cal == 1, ~weekend, ~weekend & ~hol))


def _roll(days: np.ndarray, cal: np.ndarray, step: int) -> np.ndarray:
    d = days.copy()
    for _ in range(_MAX_ROLL):
        bad = ~_is_bd(d, cal)
        if not bad.any():
            return d
        d = np.where(bad, d + step, d)
    raise _Bad


def _adjust(days: np.ndarray, cal: np.ndarray, bdc: np.ndarray) -> np.ndarray:
    ok = _is_bd(days, cal) | (bdc == 0)
    if ok.all():
        return days
    need = ~ok  # only the dates that actually fall on a non-business day are rolled
    d, c, b = days[need], cal[need], bdc[need]
    fwd = _roll(d, c, 1)
    bwd = _roll(d, c, -1)
    _, m0, _ = _civil_from_days(d)
    _, mf, _ = _civil_from_days(fwd)
    _, mb, _ = _civil_from_days(bwd)
    chosen = np.select(
        [b == 1, b == 2, b == 3, b == 4],
        [fwd, bwd, np.where(mf == m0, fwd, bwd), np.where(mb == m0, bwd, fwd)],
        default=d,
    )
    out = days.copy()
    out[need] = chosen
    return out


# ----------------------------------------------------------------------------- chunk compile
def _pack(included, coupon, principal, exps, first_inc, n, N, accrued) -> "_Chunk":
    """Left-pack each row's flows (drop periods already paid) into a dense chunk."""
    cf = np.where(included, coupon + principal, 0.0)
    width = int((n - first_inc).max())
    col = np.arange(width, dtype=_I)[None, :]
    src = np.clip(first_inc[:, None] + col, 0, N - 1)
    keep = col < (n - first_inc)[:, None]
    return _Chunk(
        cf=np.where(keep, np.take_along_axis(cf, src, axis=1), 0.0),
        exp=np.where(keep, np.take_along_axis(exps, src, axis=1), 0.0),
        accrued=accrued,
    )


def _icma_payment_segments(start, end, ref_s, ref_e, pay, valid, use, i, n, j, first_after, mat, eom, m, S, jj):
    """Mirror of compile._icma_position for basis="payment": each flow's exponent step is the
    difference of ICMA positions on the bond's OWN schedule (period k ends at k+1). A payment rolled
    past its period end is measured inside the next actual period (or, after maturity, the notional
    period anchored on maturity). Same formulas, term for term, as the scalar code."""
    plen = np.where(valid, ref_e - ref_s, 365)
    last = i == (n[:, None] - 1)
    nxt_after_mat = _add_months(mat, m, eom)
    end_next = np.where(last, nxt_after_mat[:, None], np.concatenate([end[:, 1:], end[:, -1:]], axis=1))
    len_next = np.where(last, (nxt_after_mat - mat)[:, None], np.concatenate([plen[:, 1:], plen[:, -1:]], axis=1))
    if np.any(use & ((pay < start) | (pay >= end_next) & ~last)):
        raise _Bad  # a roll crossing a whole period: leave it to the scalar compiler
    early = pay < end
    pos_pay = np.where(
        early,
        (i + 1) - (end - pay) / plen,
        np.where(last, n[:, None] + (pay - end) / len_next, (i + 2) - (end_next - pay) / len_next),
    )
    pos_s = (j + 1) - (end[jj, j] - S) / plen[jj, j]
    prev_pos = np.where(i == first_after[:, None], pos_s[:, None],
                        np.concatenate([pos_pay[:, :1], pos_pay[:, :-1]], axis=1))
    return np.where(use, pos_pay - prev_pos, 0.0)

@dataclass(slots=True)
class _Chunk:
    cf: np.ndarray  # (g, W)
    exp: np.ndarray  # (g, W)
    accrued: np.ndarray  # (g,)


def _compile_chunk(terms: Sequence[TermSheet], S: int, basis: str, dc: DayCount) -> _Chunk:
    g = len(terms)
    f = np.array([t.frequency for t in terms], dtype=_I)
    m = 12 // f
    rate = np.array([t.coupon_rate for t in terms])
    issue = np.array([to_days(t.issue_date) for t in terms], dtype=_I)
    mat = np.array([to_days(t.maturity) for t in terms], dtype=_I)
    eom = np.array([t.eom for t in terms], dtype=bool)
    cal = np.array([_CAL_CODE[t.calendar] for t in terms], dtype=_I)
    bdc = np.array([_BDC_CODE[t.bdc] for t in terms], dtype=_I)
    mbdc = np.array([_BDC_CODE[t.effective_maturity_bdc] for t in terms], dtype=_I)

    # Boundaries d_k = add_months(maturity, -k*m, eom), k = 0..K (anchored on maturity, never iterated).
    iy, im, _ = _civil_from_days(issue)
    my, mm, _ = _civil_from_days(mat)
    ymdiff = (my * 12 + mm) - (iy * 12 + im)
    K = int((ymdiff // m).max()) + 3
    if K > 12 * 100 + 5:
        raise _Bad
    ks = np.arange(K + 1, dtype=_I)[None, :]
    dk = _add_months(np.repeat(mat[:, None], K + 1, axis=1), -ks * m[:, None], eom[:, None])
    inside = dk[:, 1:] > issue[:, None]
    c = inside.sum(axis=1)  # regular dates strictly after issue (k >= 1)
    if not np.array_equal(inside, np.arange(K)[None, :] < c[:, None]) or (c >= K).any():
        raise _Bad
    n = c + 1  # periods
    N = int(n.max())
    i = np.arange(N, dtype=_I)[None, :]
    valid = i < n[:, None]
    jj = np.arange(g)
    end = dk[jj[:, None], np.clip(n[:, None] - 1 - i, 0, K)]
    start = np.concatenate([issue[:, None], end[:, :-1]], axis=1)
    quasi = dk[jj, n]
    stub = quasi != issue
    ref_s = np.where((i == 0) & stub[:, None], quasi[:, None], start)
    ref_e = end
    # Park padding on a harmless unit period so no formula sees garbage.
    pad_s = np.where(valid, start, 0)
    pad_e = np.where(valid, end, 1)
    pad_rs = np.where(valid, ref_s, 0)
    pad_re = np.where(valid, ref_e, 365)
    ff = f[:, None]
    tau = _yf_vec(dc, pad_s, pad_e, pad_rs, pad_re, ff)
    coupon = 100.0 * rate[:, None] * tau
    last = i == (n[:, None] - 1)
    principal = np.where(last, 100.0, 0.0)
    cal2 = np.broadcast_to(cal[:, None], end.shape)
    bdc2 = np.where(last, mbdc[:, None], bdc[:, None])
    pay = np.where(valid, _adjust(np.where(valid, end, S + 10_000), cal2, bdc2), 0)
    # Anything the scalar code would reject goes there.
    if np.any(valid[:, 1:] & (pay[:, 1:] < pay[:, :-1])):
        raise _Bad
    if np.any(S < issue) or np.any(S >= pay[jj, n - 1]):
        raise _Bad
    j = ((end <= S) & valid).sum(axis=1)  # first period whose end is after S
    if np.any(j >= n):
        raise _Bad
    paid_early = pay[jj, j] <= S
    accrued = np.where(
        paid_early, 0.0,
        100.0 * rate * _yf_vec(dc, start[jj, j], np.full(g, S, dtype=_I), ref_s[jj, j], ref_e[jj, j], f),
    )
    included = valid & (pay > S)
    due = included & (i < j[:, None])  # payment gap: the due, unpaid coupon is the accrued (see compile.py)
    due_coupon = np.where(due, coupon, 0.0).sum(axis=1)
    accrued = np.where(due.any(axis=1) & ~paid_early,
                       due_coupon + (accrued if basis == "scheduled" else 0.0), accrued)
    first_inc = np.where(included.any(axis=1), included.argmax(axis=1), n)
    after_j = i >= j[:, None]
    if basis == "payment":
        if dc is DayCount.ACT_ACT_ICMA:
            # payment basis chains EVERY unpaid flow, a due one (payment gap) included, from settlement
            seg = _icma_payment_segments(
                start, end, ref_s, ref_e, pay, valid, included, i, n, j, first_inc, mat, eom, m, S, jj
            )
            exps = np.where(included, np.cumsum(seg, axis=1), 0.0)
            return _pack(included, coupon, principal, exps, first_inc, n, N, accrued)
        prev = np.where(i == first_inc[:, None], S, np.concatenate([pay[:, :1], pay[:, :-1]], axis=1))
        use = included
        seg = np.where(
            use,
            ff * _remaining_vec(dc, np.where(use, start, 0), np.where(use, pay, 1), np.where(use, prev, 0),
                                pad_rs, pad_re, ff),
            0.0,
        )
    else:
        head = f * _remaining_vec(dc, start[jj, j], end[jj, j], np.full(g, S, dtype=_I), ref_s[jj, j], ref_e[jj, j], f)
        seg = np.where(i == j[:, None], head[:, None], np.where(i > j[:, None], ff * tau, 0.0))
    exps = np.where(included if basis == "payment" else included & after_j, np.cumsum(seg, axis=1), 0.0)
    return _pack(included, coupon, principal, exps, first_inc, n, N, accrued)


# ----------------------------------------------------------------------------- public API
@dataclass(slots=True)
class CompiledBatch:
    ids: list[str]
    freq: np.ndarray
    cf: np.ndarray
    exp: np.ndarray
    accrued: np.ndarray
    errors: dict[int, BondPXError]  # input index -> typed error (those rows are all-zero)
    fast: int  # bonds compiled array-wise
    fallback: int  # bonds handed to the scalar compiler


def _length_buckets(idx: list[int], size: dict[int, int]) -> list[list[int]]:
    """Split size-sorted rows into chunks whose longest schedule is within ~30% of the shortest, so
    padding to the chunk's width wastes little work (a monthly 30-year bond has 360 periods, a
    one-year annual bond 1)."""
    out: list[list[int]] = []
    cur: list[int] = []
    lo = 0
    for q in idx:
        if cur and (len(cur) >= _CHUNK or size[q] > 1.3 * lo + 2 * 365):
            out.append(cur)
            cur = []
        if not cur:
            lo = size[q]
        cur.append(q)
    if cur:
        out.append(cur)
    return out


def _solve(terms, part, S, basis, dc, scalar):
    """Compile ``part`` array-wise; if some bond cannot be reproduced, bisect so only it (and its
    immediate neighbours) fall back to the scalar compiler."""
    try:
        yield part, _compile_chunk([terms[q] for q in part], S, basis, dc)
    except _Bad:
        if len(part) == 1:
            scalar.extend(part)
            return
        mid = len(part) // 2
        yield from _solve(terms, part[:mid], S, basis, dc, scalar)
        yield from _solve(terms, part[mid:], S, basis, dc, scalar)


BYTES_PER_CELL = 16  # one float64 cash flow + one float64 exponent per padded slot


def compile_batch(
    terms: Sequence[TermSheet],
    settlement: date,
    basis: Literal["scheduled", "payment"] = "scheduled",
    max_bytes: int | None = None,
) -> CompiledBatch:
    n = len(terms)
    S = to_days(settlement)
    errors: dict[int, BondPXError] = {}
    scalar: list[int] = []
    pieces: list[tuple[list[int], _Chunk]] = []
    groups: dict[DayCount, list[int]] = {}
    for ix, t in enumerate(terms):
        # Not-yet-issued, (nearly) matured and amortising/long-stub bonds take the reference path,
        # which owns their typed errors and edge cases.
        if (t.amortization or t.record_date_days is not None or t.stub is not StubType.SHORT_FIRST
                or S < to_days(t.issue_date) or S >= to_days(t.maturity) - _NEAR_MATURITY_DAYS):
            scalar.append(ix)
        else:
            groups.setdefault(t.day_count, []).append(ix)
    fast = 0
    for dc, idx in groups.items():
        size = {q: (terms[q].maturity - terms[q].issue_date).days * terms[q].frequency for q in idx}
        idx.sort(key=size.__getitem__)
        for chunk in _length_buckets(idx, size):
            for part, ch in _solve(terms, chunk, S, basis, dc, scalar):
                pieces.append((part, ch))
                fast += len(part)
    blocks: dict[int, tuple[np.ndarray, np.ndarray, float]] = {}
    for q in scalar:
        try:
            blk = compile_cashflows(terms[q], settlement, basis)
            blocks[q] = (blk.cf, blk.exponents, blk.accrued)
        except BondPXError as exc:
            errors[q] = exc
    # Chunks are zero-padded to their own width: size the matrix by the last real flow.
    widths = [int(np.flatnonzero(ch.cf.any(axis=0))[-1]) + 1 for _, ch in pieces if ch.cf.size]
    widths += [len(v[0]) for v in blocks.values()]
    width = max(widths, default=1)
    if max_bytes is not None and n * width * BYTES_PER_CELL > max_bytes:
        raise CapacityError(
            f"batch of {n} bonds x {width} flows needs {n * width * BYTES_PER_CELL / 2**20:.0f} MiB, over the "
            f"{max_bytes / 2**20:.0f} MiB budget: use engines.iter_books to process it in slices"
        )
    cf = np.zeros((n, width))
    ex = np.zeros((n, width))
    acc = np.zeros(n)
    for part, ch in pieces:
        w = min(ch.cf.shape[1], width)
        rows_ix = np.asarray(part)
        cf[rows_ix, :w] = ch.cf[:, :w]
        ex[rows_ix, :w] = ch.exp[:, :w]
        acc[rows_ix] = ch.accrued
    for q, (a_, b_, c_) in blocks.items():
        cf[q, : len(a_)] = a_
        ex[q, : len(b_)] = b_
        acc[q] = c_
    return CompiledBatch(
        ids=[t.id for t in terms],
        freq=np.array([t.frequency for t in terms], dtype=np.float64),
        cf=cf, exp=ex, accrued=acc, errors=errors, fast=fast, fallback=len(scalar),
    )

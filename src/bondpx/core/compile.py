"""Compile a (term sheet, settlement) pair into plain numeric arrays.

This is the only place dates and calendars touch the pricing maths. Everything downstream
(scalar, numpy batch) works on ``CashflowBlock`` arrays alone.

Conventions
-----------
* Amounts are per 100 of the face OUTSTANDING at settlement.
* Future flows are those with ``pay_date > settlement``.
* Discount exponents are cumulative in compounding periods:
  ``e_first = f * tau(settlement, end_of_current_period; ref)`` and each later flow adds
  ``f * tau(period)``. For ACT/ACT ICMA a regular period adds exactly 1.
* A coupon that is due but not yet paid at settlement (a payment gap) stays a future flow and is
  also the accrued: exponent 0 in the scheduled basis, discounted to its payment date in the
  payment basis (QuantLib's treatment).

Discount basis
--------------
``basis="scheduled"`` (default) chains exponents over the *unadjusted* accrual periods, so a
holiday that postpones a payment never perturbs the yield maths (consistent with the SEBI rule
that later coupon dates are not disturbed). ``basis="payment"`` chains over the *adjusted*
payment dates; this is what QuantLib does and is used for the parity suite.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from functools import lru_cache
from typing import Literal

import numpy as np

from ..dates.arith import add_months
from ..daycount.conventions import DayCount, thirty_360_days, year_fraction
from ..errors import BondPXError, ValidationError
from ..models.termsheet import TermSheet
from ..schedule.generator import schedule_for_settlement


@dataclass(frozen=True, slots=True, eq=False)
class CashflowBlock:
    bond_id: str
    settlement: date
    freq: int
    cf: np.ndarray  # shape (n,), per 100 outstanding
    exponents: np.ndarray  # shape (n,), compounding-period exponents
    years: np.ndarray  # shape (n,), ACT/365F years from settlement to payment (curve discounting)
    pay_dates: tuple[date, ...]
    accrued: float  # per 100 outstanding
    outstanding: float  # per 100 original face




_NON_ADDITIVE = (DayCount.THIRTY_360_US, DayCount.THIRTY_E_360)


def _remaining(dc: DayCount, start: date, end: date, frm: date, ref_s: date, ref_e: date, freq: int) -> float:
    """Year fraction from ``frm`` to ``end`` for a period that starts on ``start``.

    30/360 day counts are not additive across sub-periods (30 Jan -> 31 Jan -> 28 Feb != 30 Jan -> 28 Feb),
    so the market convention (QuantLib's stepwise discount time, Excel's DSC = E - A) measures the
    remaining part as "period days to end minus period days to frm". For every other day count the two
    forms are identical, so the direct fraction is used. ``frm`` may precede ``start`` (a payment rolled
    back by PRECEDING); the 30/360 difference is then simply signed.
    """
    if dc in _NON_ADDITIVE:
        eu = dc is DayCount.THIRTY_E_360
        return (thirty_360_days(start, end, eu) - thirty_360_days(start, frm, eu)) / 360.0
    return year_fraction(dc, frm, end, ref_s, ref_e, freq)


def _icma_position(periods, ts: TermSheet, d: date) -> float:
    """ACT/ACT ICMA position of ``d`` in coupon periods, measured on the bond's OWN schedule.

    Period k ends at position k+1; inside it, position = k+1 - (end - d) / (ref_end - ref_start), so the
    first (stub) period is scaled by its quasi-coupon reference period (Rule 251). A date after maturity
    (a final payment rolled forward) is measured on the notional period after maturity, anchored on the
    maturity day. ICMA year fraction between two dates = (position difference) / frequency. This replaces
    walking notional periods by month arithmetic from a period end, which drifts off the schedule after a
    clamped date (29 Feb + 1 month = 29 Mar, but the bond's next coupon is 30 Mar): independent review.
    """
    last = periods[-1]
    if d >= last.accrual_end:
        nxt = add_months(ts.maturity, 12 // ts.frequency, ts.eom)
        return len(periods) + (d - last.accrual_end).days / (nxt - last.accrual_end).days
    for k, p in enumerate(periods):
        if d < p.accrual_end:
            return k + 1 - (p.accrual_end - d).days / (p.ref_end - p.ref_start).days
    raise AssertionError("unreachable")  # pragma: no cover


@lru_cache(maxsize=65536)
def compile_cashflows(
    ts: TermSheet, settlement: date, basis: Literal["scheduled", "payment"] = "scheduled"
) -> CashflowBlock:
    periods = schedule_for_settlement(ts, settlement)
    if settlement < ts.issue_date:
        raise ValidationError(f"settlement {settlement} is before issue date {ts.issue_date}")
    if settlement >= periods[-1].pay_date:
        raise ValidationError(f"settlement {settlement} is on or after final payment {periods[-1].pay_date}")

    # Current accrual period j: accrual_start <= settlement < accrual_end.
    j = next((i for i, p in enumerate(periods) if p.accrual_start <= settlement < p.accrual_end), None)
    if j is None:
        # Settlement is on/after the final unadjusted maturity but before the (rolled) payment date,
        # e.g. maturity on a Saturday paid on Monday: the last period is fully accrued and still unpaid.
        j = len(periods) - 1
    pj = periods[j]
    accrual_to = min(settlement, pj.accrual_end)  # never accrue past the period end
    # A coupon can be PAID before its accrual period ends (PRECEDING-type conventions, SEBI's
    # "maturity on a holiday is paid the previous working day"). Once paid, the seller has received
    # the whole period, so nothing is accrued to the buyer, and the outstanding is the next period's.
    paid_early = pj.pay_date <= settlement
    freq = ts.frequency
    dc = ts.day_count

    # Ex-coupon (record date): SEBI fixes the record date a set number of days before the payment
    # due date; whoever holds the bond on it receives that payment. A buyer settling on or after it
    # gets nothing from that period, so the flow drops out of the price and, as in the gilt market,
    # accrued turns negative (the seller owes the buyer the days from settlement to period end),
    # which keeps the clean price continuous across the record date. See docs/CONVENTIONS.md.
    rd = ts.record_date_days

    def is_ex(p) -> bool:
        return rd is not None and settlement < p.pay_date and settlement >= p.pay_date - timedelta(days=rd)

    ex_j = (not paid_early) and is_ex(pj)
    if ex_j and j == len(periods) - 1:
        raise ValidationError(
            f"settlement {settlement} is inside the record-date window of the final payment: "
            "the buyer would receive no cash flows"
        )
    out_period = periods[j + 1] if (paid_early or ex_j) else pj
    out_frac = out_period.outstanding / 100.0

    if paid_early:
        accrued = 0.0
    elif ex_j:
        # The coupon is quoted per 100 of period j's outstanding; the buyer's unit is out_period's.
        accrued = -100.0 * ts.coupon_rate * year_fraction(
            dc, settlement, pj.accrual_end, pj.ref_start, pj.ref_end, freq
        ) * (pj.outstanding / out_period.outstanding)
    else:
        accrued = 100.0 * ts.coupon_rate * year_fraction(
            dc, pj.accrual_start, accrual_to, pj.ref_start, pj.ref_end, freq
        )
    # Payment gap: settlement after a coupon's period end but before its (rolled) payment date, e.g.
    # on the weekend between a Saturday coupon date and its Monday payment. The due coupon is still in
    # the buyer's cash flows, so it must also be in the accrued, or the clean price jumps by a whole
    # coupon for those days (an ex coupon counts 0). basis="scheduled" adds the days already accrued in
    # the new period, so the clean price is continuous; basis="payment" uses the due coupon alone,
    # exactly as QuantLib does (its accrued is the next payment's coupon only).
    due = [p for i, p in enumerate(periods) if i < j and p.pay_date > settlement]
    if due and not paid_early:
        due_coupon = sum(p.coupon for p in due if not is_ex(p)) / out_frac
        accrued = due_coupon + (accrued if basis == "scheduled" else 0.0)

    cfs: list[float] = []
    exps: list[float] = []
    yrs: list[float] = []
    pays: list[date] = []
    if basis not in ("scheduled", "payment"):
        raise ValidationError(f"unknown discount basis {basis!r}")
    cum = freq * _remaining(dc, pj.accrual_start, pj.accrual_end, accrual_to, pj.ref_start, pj.ref_end, freq)
    cum_pay = 0.0  # running exponent for basis="payment"
    prev_pay = settlement
    for i, p in enumerate(periods):
        if p.pay_date <= settlement:
            continue
        if i < j and basis == "scheduled":  # due but unpaid at settlement: unadjusted dates, time 0
            e = 0.0
        elif basis == "payment":  # discounted to its actual payment date, as QuantLib does
            if dc is DayCount.ACT_ACT_ICMA:
                cum_pay += _icma_position(periods, ts, p.pay_date) - _icma_position(periods, ts, prev_pay)
            else:
                cum_pay += freq * _remaining(dc, p.accrual_start, p.pay_date, prev_pay, p.ref_start, p.ref_end, freq)
            prev_pay = p.pay_date
            e = cum_pay
        else:
            if i > j:
                cum += freq * year_fraction(dc, p.accrual_start, p.accrual_end, p.ref_start, p.ref_end, freq)
            e = cum
        if is_ex(p):
            # The record date of this payment has passed: the seller keeps it. Checked for EVERY
            # future payment, not only the current period's: with a long record window and short
            # periods (monthly, 28-day February) the next coupon can be ex as well (as in QuantLib).
            continue
        cfs.append((p.coupon + p.principal) / out_frac)
        exps.append(e)
        yrs.append((p.pay_date - settlement).days / 365.0)
        pays.append(p.pay_date)
    if not cfs:
        raise ValidationError(
            f"settlement {settlement} is inside the record-date window of every remaining payment: "
            "the buyer would receive no cash flows"
        )
    packed = np.array((cfs, exps, yrs), dtype=np.float64)  # one allocation; rows are contiguous views
    packed.setflags(write=False)
    return CashflowBlock(
        bond_id=ts.id,
        settlement=settlement,
        freq=freq,
        cf=packed[0],
        exponents=packed[1],
        years=packed[2],
        pay_dates=tuple(pays),
        accrued=accrued,
        outstanding=out_period.outstanding,
    )


def _compile_chunk(args: tuple[list[TermSheet], date, str]) -> list[CashflowBlock | BondPXError]:
    terms, settlement, basis = args
    out: list[CashflowBlock | BondPXError] = []
    for ts in terms:
        try:
            out.append(compile_cashflows(ts, settlement, basis))  # type: ignore[arg-type]
        except BondPXError as exc:
            out.append(exc)
    return out


def compile_many(
    terms: Sequence[TermSheet],
    settlement: date,
    basis: Literal["scheduled", "payment"] = "scheduled",
    workers: int = 1,
) -> list[CashflowBlock | BondPXError]:
    """Compile many bonds, optionally across processes. Bonds are independent, so this is a plain
    data-parallel map; results keep the input order and a bond that cannot be priced yields its
    typed error in place instead of aborting the batch. Below ~2000 bonds a pool costs more than it
    saves, so small inputs always run in-process."""
    if workers <= 1 or len(terms) < 2000:
        return _compile_chunk((list(terms), settlement, basis))
    from concurrent.futures import ProcessPoolExecutor

    size = -(-len(terms) // (workers * 4))
    chunks = [(list(terms[i : i + size]), settlement, basis) for i in range(0, len(terms), size)]
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return [r for part in pool.map(_compile_chunk, chunks) for r in part]

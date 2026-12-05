"""Speed and agreement benchmark: bondpx batch engine vs QuantLib (Python bindings), same bonds.

What is compared, stage by stage, on the SAME term sheets, settlement date and yields:
  setup        QuantLib: build Schedule + FixedRateBond      bondpx: BatchBook.from_terms (vectorised compile)
  price        QuantLib: bond.cleanPrice(y, ...) in a loop    bondpx: one vectorised call for the book
  yield        QuantLib: bond.bondYield(price, ...) in a loop bondpx: one vectorised Newton call
  end-to-end   setup + price

Honest framing: this compares QuantLib's per-bond Python API with a vectorised numpy engine. It
shows what a Python user gets for a whole book; it is not a claim about QuantLib's C++ core, which
would need a C++ harness to compare fairly.
"""
from __future__ import annotations

import time
from datetime import date

import numpy as np

from ..core import compile_cashflows
from ..datagen import gen_termsheets
from ..daycount import DayCount
from ..engines import BatchBook, clean_from_yields, yields_from_dirty
from ..errors import BondPXError
from ..models import parse_termsheet
from ..schedule import generate_schedule
from ..schedule.generator import schedule_for_settlement
from .stats import rate_summary, speedup_summary, trials

SETTLE = date(2026, 12, 7)
_QL_DAYCOUNTS = [d for d in DayCount if d is not DayCount.ACT_ACT_INDIA]
_FREQ = {1: "Annual", 2: "Semiannual", 4: "Quarterly", 12: "Monthly"}
_BDC = {"UNADJUSTED": "Unadjusted", "FOLLOWING": "Following", "MODIFIED_FOLLOWING": "ModifiedFollowing",
        "PRECEDING": "Preceding", "MODIFIED_PRECEDING": "ModifiedPreceding"}


def _qdate(ql, d: date):
    return ql.Date(d.day, d.month, d.year)


def _build_ql(ql, ts):
    cal = ql.WeekendsOnly() if ts.calendar != "NONE" else ql.NullCalendar()
    freq = getattr(ql, _FREQ[ts.frequency])
    sched = ql.Schedule(_qdate(ql, ts.issue_date), _qdate(ql, ts.maturity), ql.Period(freq), cal,
                        ql.Unadjusted, ql.Unadjusted, ql.DateGeneration.Backward, ts.eom)
    dc = {
        DayCount.THIRTY_360_US: lambda: ql.Thirty360(ql.Thirty360.BondBasis),
        DayCount.THIRTY_E_360: lambda: ql.Thirty360(ql.Thirty360.European),
        DayCount.ACT_360: lambda: ql.Actual360(),
        DayCount.ACT_365F: lambda: ql.Actual365Fixed(),
        DayCount.ACT_ACT_ISDA: lambda: ql.ActualActual(ql.ActualActual.ISDA),
        DayCount.ACT_ACT_ICMA: lambda: ql.ActualActual(ql.ActualActual.ISMA, sched),
    }[ts.day_count]()
    bond = ql.FixedRateBond(0, 100.0, sched, [ts.coupon_rate], dc, getattr(ql, _BDC[ts.bdc.value]), 100.0,
                            _qdate(ql, ts.issue_date), cal)
    return bond, dc, freq


def _explain(ts) -> str:
    """Classify a disagreement into one of the verified convention differences (docs/CONVENTIONS.md).

    Anything else is UNEXPLAINED and fails the test suite: a former "30/360 chain" category turned out
    to hide a real bug (SUBMISSION.md section 8), so categories are only the ones checked against QuantLib's own
    formulas in tests/test_quantlib_parity.py.
    """
    periods = generate_schedule(ts)
    if ts.day_count is DayCount.ACT_ACT_ICMA:
        p0 = periods[0]
        if len(periods) == 1:
            return "ACT/ACT ICMA one-period bond (QuantLib's schedule counter ignores the reference period)"
        if p0.ref_start != p0.accrual_start:
            import QuantLib as ql

            ql_start = _qdate(ql, p0.ref_end) - ql.Period(12 // ts.frequency, ql.Months)
            if ts.eom and ql.Date.isEndOfMonth(_qdate(ql, p0.ref_end)):
                ql_start = ql.Date.endOfMonth(ql_start)
            if ql_start != _qdate(ql, p0.ref_start):
                return "ACT/ACT ICMA stub quasi-coupon date (bond's own coupon day vs first coupon minus tenor)"
    return "UNEXPLAINED"


def _stage(n: int, ql_secs: np.ndarray, ours_secs: np.ndarray, **extra) -> dict:
    """One benchmark stage: both rates with CIs and the speedup with its CI (median of trials)."""
    q, o, sp = rate_summary(n, ql_secs), rate_summary(n, ours_secs), speedup_summary(ql_secs, ours_secs)
    return {
        "quantlib_bonds_per_sec": q["median"], "bondpx_bonds_per_sec": o["median"], "speedup": sp["median"],
        "speedup_ci95": sp["ci95"], "quantlib": q, "bondpx": o, **extra,
    }


def run_ql_compare(n: int = 10_000, seed: int = 1, reps: int = 10) -> dict:
    try:
        import QuantLib as ql
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("QuantLib is a dev dependency: run `uv sync --group dev`") from exc

    ql.Settings.instance().evaluationDate = _qdate(ql, SETTLE)
    sd = _qdate(ql, SETTLE)
    raws = [r for r in gen_termsheets(n * 2, seed=seed) if r["day_count"] != "ACT_ACT_INDIA"]

    # Keep only bonds both engines can build, so the timed work is identical on both sides.
    terms: list = []
    ql_bonds: list = []
    t_ours_scalar_setup = t_ql_setup = 0.0
    ql_unsupported = 0
    for r in raws:
        if len(terms) >= n:
            break
        ts = parse_termsheet(r)
        try:
            t = time.perf_counter(); b = compile_cashflows(ts, SETTLE, "payment"); dt_o = time.perf_counter() - t
            if not (b.exponents > 0).any():
                continue
            t = time.perf_counter(); qb = _build_ql(ql, ts); dt_q = time.perf_counter() - t
        except (BondPXError, RuntimeError):
            continue
        try:  # probe (untimed): QuantLib's ACT/ACT ISMA raises when an adjusted date leaves its schedule
            qb[0].cleanPrice(0.08, qb[1], ql.Compounded, qb[2], sd)
        except RuntimeError:
            ql_unsupported += 1
            continue
        terms.append(ts); ql_bonds.append(qb)
        t_ours_scalar_setup += dt_o; t_ql_setup += dt_q
    N = len(terms)

    # Every stage is timed over repeated trials (median, bootstrap 95% CI; see bench/stats.py).
    # bondpx setup as shipped: vectorised compile straight into the padded arrays, caches cleared
    # before every trial so each one does the full work. QuantLib setup: build Schedule + bond.
    def clear() -> None:
        for fn in (compile_cashflows, generate_schedule, schedule_for_settlement):
            fn.cache_clear()

    reps_setup = max(3, reps)
    s_ql_setup = trials(lambda: [_build_ql(ql, ts) for ts in terms], reps_setup)
    s_ours_setup = trials(lambda: BatchBook.from_terms(terms, SETTLE, "payment"), reps_setup, setup=clear)
    book = BatchBook.from_terms(terms, SETTLE, "payment")

    y = np.random.default_rng(seed).uniform(0.045, 0.14, N)
    yl = y.tolist()
    comp = ql.Compounded

    def ql_price():
        return [bd.cleanPrice(yy, dc, comp, fq, sd) for (bd, dc, fq), yy in zip(ql_bonds, yl)]

    ql_clean = ql_price()
    ours_clean = clean_from_yields(book, y)
    s_ql_price = trials(ql_price, reps)
    s_ours_price = trials(lambda: clean_from_yields(book, y), 2 * reps)

    prices = [c + bd.accruedAmount(sd) for (bd, _, _), c in zip(ql_bonds, ql_clean)]

    def ql_yield():
        out = []
        for (bd, dc, fq), c in zip(ql_bonds, ql_clean):
            try:
                out.append(bd.bondYield(ql.BondPrice(c, ql.BondPrice.Clean), dc, comp, fq, sd, 1e-12, 200))
            except RuntimeError:
                out.append(float("nan"))
        return out

    ql_y = np.array(ql_yield())
    dirty = np.array(prices)
    ours_y = yields_from_dirty(book, dirty)
    s_ql_yield = trials(ql_yield, max(2, reps // 2))
    s_ours_yield = trials(lambda: yields_from_dirty(book, dirty), reps)
    m = min(len(s_ql_setup), len(s_ql_price), len(s_ours_setup), len(s_ours_price))
    s_ql_e2e = s_ql_setup[:m] + s_ql_price[:m]
    s_ours_e2e = s_ours_setup[:m] + s_ours_price[:m]

    diff = np.abs(np.array(ql_clean) - ours_clean)
    agree = diff <= 1e-8
    ydiff = np.abs(ours_y - y)[agree]  # yield round trip is only meaningful where prices agree
    reasons: dict[str, int] = {}
    for i in np.flatnonzero(~agree):
        k = _explain(terms[i])
        reasons[k] = reasons.get(k, 0) + 1
    ok_ql_y = np.isfinite(ql_y)
    rate = lambda secs: round(N / secs)
    return {
        "bonds": N,
        "bonds_skipped_quantlib_cannot_price": ql_unsupported,
        "settlement": SETTLE.isoformat(),
        "setup": _stage(N, s_ql_setup, s_ours_setup,
                        bondpx_scalar_reference_bonds_per_sec=rate(t_ours_scalar_setup)),
        "price_from_yield": _stage(N, s_ql_price, s_ours_price),
        "yield_from_price": _stage(N, s_ql_yield, s_ours_yield),
        "end_to_end_setup_plus_price": _stage(N, s_ql_e2e, s_ours_e2e),
        "agreement": {
            "clean_price_within_1e-8": int(agree.sum()), "of": N,
            "max_abs_diff_where_agreeing": float(diff[agree].max()) if agree.any() else None,
            "disagreeing_bonds": int((~agree).sum()),
            "round_trip_yield_max_abs_error_bondpx_where_prices_agree": float(ydiff.max()),
            "disagreements_by_documented_cause": reasons,
            "round_trip_yield_max_abs_error_quantlib": float(np.nanmax(np.abs(ql_y[ok_ql_y] - y[ok_ql_y]))) if ok_ql_y.any() else None,
            "quantlib_yield_solver_failures": int((~ok_ql_y).sum()),
            "note": "Every disagreeing bond is classified; UNEXPLAINED must be 0. Causes are documented in docs/CONVENTIONS.md.",
        },
        "framing": "QuantLib's per-bond Python API vs a vectorised numpy batch engine, one process. "
                   "Not a comparison of QuantLib's C++ core.",
    }

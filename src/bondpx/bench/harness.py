"""Benchmark harness: honest numbers with the environment captured next to them."""
from __future__ import annotations

import platform
import sys
import time
import tracemalloc
from datetime import date

import numpy as np

from ..datagen import gen_termsheets
from ..engines import BatchBook, dirty_from_yields, yields_from_dirty
from ..engines.replay import PATTERNS, TickReplay, synthetic_ticks, tick_stream
from ..engines.scalar import price_bond
from ..models import Quote, parse_termsheet
from .stats import rate_summary, trials

SETTLE = date(2026, 12, 7)


def _book(n: int, seed: int):
    """(raw term sheets of the bonds kept, BatchBook): bonds that cannot be priced are dropped."""
    raws = gen_termsheets(n, seed=seed)
    book = BatchBook.from_terms([parse_termsheet(r) for r in raws], SETTLE, "scheduled", on_error="skip")
    book = book.select((book.exp > 0).any(axis=1))
    assert book.source_index is not None
    return [raws[int(i)] for i in book.source_index], book


def quick_replay(n_bonds: int = 1000, ticks: int = 200_000) -> float:
    _, book = _book(n_bonds, 3)
    tr = TickReplay.start(book, np.full(len(book), 0.07))
    idx, y = synthetic_ticks(len(book), ticks, seed=5)
    t0 = time.perf_counter()
    for s in range(0, ticks, 1000):
        tr.apply(idx[s:s + 1000], y[s:s + 1000])
    return ticks / (time.perf_counter() - t0)


def _pct(us: np.ndarray) -> dict:
    if len(us) == 0:
        return {}
    return {f"p{q}": round(float(np.percentile(us, q)), 2) for q in (50, 99, 99.9)} | {"max": round(float(us.max()), 1)}


def run_tick_workloads(book: BatchBook, ticks: int, seed: int, single: int = 20_000) -> dict:
    """Replay under three workload patterns (engines/replay.py:tick_stream).

    * throughput: the whole stream in its batches, ticks per second;
    * batch latency: wall time per batch (bursts and quiet batches separately for "bursty");
    * single-tick latency: one tick per call, the latency a lone market update actually sees.
    """
    out: dict = {}
    for pattern in PATTERNS:
        idx, y, batches = tick_stream(len(book), ticks, pattern, seed=seed + 1)
        tr = TickReplay.start(book, np.full(len(book), 0.07))
        lat = np.empty(len(batches))
        s = 0
        t0 = time.perf_counter()
        for k, n in enumerate(batches.tolist()):
            a = time.perf_counter_ns()
            tr.apply(idx[s:s + n], y[s:s + n])
            lat[k] = (time.perf_counter_ns() - a) / 1e3
            s += n
        total = time.perf_counter() - t0
        res: dict = {"ticks": int(ticks), "ticks_per_sec": round(ticks / total), "batches": int(len(batches))}
        if pattern == "bursty":
            big = batches >= 5000
            res["burst_batch_latency_us"] = _pct(lat[big]) | {"batches": int(big.sum())}
            res["quiet_batch_latency_us"] = _pct(lat[~big]) | {"batches": int((~big).sum())}
        else:
            res["batch_of_1000_latency_us"] = _pct(lat)
        m = min(single, ticks)
        one = np.empty(m)
        for k in range(m):
            a = time.perf_counter_ns()
            tr.apply(idx[k:k + 1], y[k:k + 1])
            one[k] = (time.perf_counter_ns() - a) / 1e3
        res["single_tick_latency_us"] = _pct(one)
        out[pattern] = res
    out["note"] = ("Uniform: every bond equally likely. Skewed: Zipf activity, a few hot bonds take most ticks. "
                   "Bursty: quiet batches of 1-20 ticks and bursts of 5k-20k. Replayed state equals a full "
                   "reprice bit for bit in any batching (tests/test_replay.py).")
    return out


def _env() -> dict:
    return {"python": sys.version.split()[0], "numpy": np.__version__, "platform": platform.platform(),
            "machine": platform.machine(), "processor": platform.processor() or "n/a"}


def _worst_case_terms(n: int) -> list:
    """Every bond a 30-year monthly ACT/365F bond: the widest schedule the generator never produces."""
    out = []
    for i in range(n):
        issue = date(2026, 1, 1 + i % 28)
        out.append(parse_termsheet({
            "id": f"W{i:06d}", "issue_date": issue.isoformat(), "maturity": date(2056, 1, 1 + i % 28).isoformat(),
            "coupon_rate": 0.0725, "frequency": 12, "day_count": "ACT_365F", "calendar": "NONE", "bdc": "UNADJUSTED",
        }))
    return out


def _clear_caches() -> None:
    from ..core import compile_cashflows
    from ..schedule.generator import generate_schedule, schedule_for_settlement

    for fn in (compile_cashflows, generate_schedule, schedule_for_settlement):
        fn.cache_clear()


def run_bench(n: int = 100_000, ticks: int = 2_000_000, seed: int = 1, reps: int = 20) -> dict:
    """Throughput with repeated trials: median and seeded bootstrap 95% CI per stage (bench/stats.py)."""
    terms = [parse_termsheet(r) for r in gen_termsheets(n, seed=seed)]
    s_compile = trials(lambda: BatchBook.from_terms(terms, SETTLE, "scheduled", on_error="skip"),
                       max(3, reps // 4), setup=_clear_caches)
    raws, book = _book(n, seed)
    N = len(book)
    rng = np.random.default_rng(seed)
    y = rng.uniform(0.045, 0.14, N)

    s_price = trials(lambda: dirty_from_yields(book, y), reps)
    d = dirty_from_yields(book, y)
    s_ytm = trials(lambda: yields_from_dirty(book, d), max(5, reps // 2))
    back = yields_from_dirty(book, d)
    max_err = float(np.max(np.abs(back - y)))
    price_rate = rate_summary(N, s_price)
    ytm_rate = rate_summary(N, s_ytm)

    # Peak traced memory (numpy allocations included) of compile + one pricing pass, fresh caches.
    _clear_caches()
    tracemalloc.start()
    mb = BatchBook.from_terms(terms, SETTLE, "scheduled", on_error="skip")
    dirty_from_yields(mb, np.full(len(mb), 0.08))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    book_mib = (book.cf.nbytes + book.exp.nbytes) / 2**20
    del mb

    # Worst case: every bond 30-year monthly (360 flows), 20% of the book size.
    wn = max(1000, n // 5)
    wterms = _worst_case_terms(wn)
    s_wcompile = trials(lambda: BatchBook.from_terms(wterms, SETTLE, "scheduled"), 3, setup=_clear_caches)
    wbook = BatchBook.from_terms(wterms, SETTLE, "scheduled")
    wy = np.full(wn, 0.08)
    s_wprice = trials(lambda: dirty_from_yields(wbook, wy), max(5, reps // 2))
    wd = dirty_from_yields(wbook, wy)
    s_wytm = trials(lambda: yields_from_dirty(wbook, wd), 5)
    worst = {
        "bonds": wn, "flows_per_bond": int(wbook.cf.shape[1]),
        "book_mib": round((wbook.cf.nbytes + wbook.exp.nbytes) / 2**20, 1),
        "compile_bonds_per_sec": rate_summary(wn, s_wcompile),
        "price_from_yield_bonds_per_sec": rate_summary(wn, s_wprice),
        "yield_from_price_bonds_per_sec": rate_summary(wn, s_wytm),
        "flows_per_sec_price": round(wn * wbook.cf.shape[1] / float(np.median(s_wprice))),
    }

    # scalar reference throughput (what the batch engine is compared against)
    sample = list(zip(raws, y))[:2000]
    parsed = [(parse_termsheet(r), v) for r, v in sample]
    t = time.perf_counter(); ok = 0
    for ts, v in parsed:
        try:
            price_bond(ts, SETTLE, Quote(type="yield", value=float(v))); ok += 1
        except Exception:
            pass
    scalar_rate = ok / (time.perf_counter() - t)

    tick_replay = run_tick_workloads(book, ticks, seed)
    return {
        "environment": _env(),
        "bonds_priced": N,
        "compile_cashflows_seconds": round(float(np.median(s_compile)), 3),
        "compile_bonds_per_sec": rate_summary(n, s_compile),
        "batch_price_from_yield": {"bonds_per_sec": price_rate["median"], **price_rate},
        "batch_yield_from_price": {"bonds_per_sec": ytm_rate["median"], **ytm_rate,
                                   "round_trip_max_abs_yield_error": max_err},
        "memory": {"book_mib": round(book_mib, 1), "peak_traced_mib_compile_and_price": round(peak / 2**20, 1)},
        "worst_case_book_30y_monthly": worst,
        "scalar_full_pipeline_bonds_per_sec": round(scalar_rate),
        "tick_replay": tick_replay,
        "notes": "Single process. Rates are medians of repeated trials with a seeded bootstrap 95% CI of the median "
                 "(within-run noise only; see bench/stats.py). Compilation is reported separately from pricing.",
    }

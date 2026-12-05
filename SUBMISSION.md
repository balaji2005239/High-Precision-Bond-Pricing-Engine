# Submission Header: Problem 1 - High-Precision Bond Pricing Engine
Candidate Name: P Balaji Subramanian  
Institution & Roll Identifier: VIT Vellore | 23BDS0271  
GitHub Repository Link: https://github.com/balaji2005239/High-Precision-Bond-Pricing-Engine  
Target Commit Hash: <b4946fb6c46bb9e8b9bdc99f337cdc5f429b7355>

## 1. Problem Definition
Given a term sheet (coupon, frequency, day count, calendar, business-day rule, stub, amortisation),
a settlement date and a quote (yield, clean, dirty or Z-spread), return exact clean/dirty price,
accrued interest, yield to maturity, Macaulay/modified duration, convexity, DV01, yield elasticity
and Z-spread - deterministically, for a whole book, at high throughput. Plus: price elasticity of
demand from RFQ data, and tick replay with incremental repricing.

## 2. Solution Approach with usecase
Use case: load a book and quotes (CSV/JSON), `make run`, read prices, risk and warnings; ticks reprice incrementally.

Street-convention pricing: dirty = sum CF_k (1+y/f)^-e_k, with cumulative exponents from the day
count (ACT/ACT ICMA is exactly 1 per regular period). Dates are touched only in cash-flow compilation ; everything after works on flat float arrays. Yield solving uses the fact that
price is strictly decreasing and convex in yield for positive flows, so the yield is unique. Newton
runs on ln(price) inside a bisection bracket, and every result is verified by repricing. Seven day
counts (incl. SEBI's ACT/ACT India 366-day rule) and two discount bases: `scheduled` (default;
a holiday-shifted payment does not disturb later periods, as SEBI requires) and `payment` (QuantLib's).

## 3. User Interface Design
`make ui` serves a single-page web UI: enter a bond and a yield or price, get
clean/dirty/accrued, yield, duration, convexity, DV01, the remaining cash flows and a price-yield chart; seven
presets. `make run` is the
batch CLI (table + `results.json/csv`); `/price` and `/analyze` are the HTTP API.

## 4. System Architecture & Technical Approach
`dates` -> `daycount` -> `schedule` (backward roll from maturity, short first stub, EOM, amortisation)
-> `core.compile` / `core.vcompile` -> `core.{pricing,solver,risk,curve}` ->
`engines.scalar` (reference) / `engines.batch` (numpy, rows bucketed by length) / `engines.replay`.
Typed errors only; no function returns NaN.

## 5. Invariants, Concurrency & Edge Conditions
Property-tested with Hypothesis on random term sheets: I1 dirty = clean + accrued; I2 price-yield
round trip; I3 strictly decreasing and convex; I4 accrued bounds; I7 unique yield or typed error,
never NaN; I8 par bond at par on coupon dates; I9 analytic duration/convexity vs finite differences;
I10 byte-identical output across processes; I11 batch engine equals scalar engine. Parity against
QuantLib on 400 random bonds; published Excel PRICE/YIELD reference values. Edge cases: leap days, settlement on a coupon date, one day to
maturity, zero coupon, negative and extreme yields, deep discounts, single-stub bonds, amortising
bonds, a payment inside a holiday gap, and a bond whose only remaining flow has zero discount time
(no yield exists; refused). 250 tests, 94% line coverage. Elasticity is scored on 60 unseen seeds; adversarial suite covers NaN/inf, negative
face, reversed dates, price <= 0.

## 6. Empirical Benchmarks & Performance Metrics (`bench/*.json`; aarch64 Linux VM, Python 3.12, one process)
Medians of repeated trials with bootstrap 95% CIs. 100,000 bonds: compile 0.62 s, price from yield 4.3M
bonds/s, yield from price 227k bonds/s. Tick replay: 2.5-3.1M ticks/s across uniform, skewed and bursty
streams; a lone tick takes 4.1 us (p50), 5.5 us (p99). Against QuantLib's Python API on the same 10,000 bonds,
three full runs: setup 1.4x faster, pricing 10-13x, yield solving 4.7-5.9x, end to end 1.7x. Profiling found setup 4x slower than QuantLib and 91% batch padding; numpy date arithmetic and length bucketing fixed both. Prices agree to 1e-8 on 9,980 of 10,000 bonds (204 more were skipped:
QuantLib cannot price them); the 20 others are one-period ICMA bonds where QuantLib's schedule counter
disagrees with its own ISMA formula.

## 7. Trade-Off Analysis & Scalability Limits
Calendar `IN` has the 15 NSE 2026 holidays (NSE circular 71775); other years fall back to weekends, flagged per result.
Ex-coupon handling is opt-in (`record_date_days`). Fixed-rate only; callable, floating, inflation-linked out. 
Batch memory is N x longest schedule: one 100-year monthly bond lifts a 100k book to 2.7 GB. Books over 1 GiB get a typed `CapacityError`; `iter_books` prices them in length-grouped slices (that book: 0.8 s and +0.57 GB). Curve discounting is scalar. Elasticity (log-log OLS, synthetic RFQs priced by the engine) has low R2 by construction; the slope CI has 95% coverage in tests.

## 8. AI Assistance Audit Log
Tools: Claude (Sonnet and Opus, via Claude Code and claude.ai); QuantLib as independent oracle. Mistakes found:
1. 30/360 first discount period. AI counted days directly (30 Mar to 31 Mar = 0); its test comment invented a QuantLib behaviour that hid it. An independent review found it; fix: (period days to end minus days to settlement)/360.
2. Solver stall returned a wrong yield silently. Hypothesis (I7) caught it; every yield is now verified by repricing, else a typed error.

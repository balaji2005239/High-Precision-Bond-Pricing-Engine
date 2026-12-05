# Submission Header: Problem 1 - High-Precision Bond Pricing Engine
Candidate Name: P Balaji Subramanian  
Institution & Roll Identifier: VIT Vellore | 23BDS0271  
GitHub Repository Link: https://github.com/balaji2005239/High-Precision-Bond-Pricing-Engine  
Target Commit Hash: ab04caee555787f21511f29d0a5428d66d1e83eb

## 1. Problem Definition
Given a term sheet (coupon, frequency, day count, calendar, business-day rule, stub, amortisation), a settlement date and a quote (yield, clean, dirty or Z-spread), return clean/dirty price, accrued, yield, duration, convexity, DV01, yield elasticity and Z-spread: deterministically, for a whole book, at high throughput. Also price elasticity of demand from RFQ data, and tick replay with incremental repricing.

## 2. Solution Approach with usecase
A desk prices a book against quotes and watches it tick:
1. Supply term sheets, quotes and optional curve and RFQ files (JSON/CSV),.
2. `make run` validates every row; a bad row is rejected alone with a field-named error.
3. Each bond gets prices, accrued, yield, risk, Z-spread and warnings.
4. Ticks reprice only the bonds that changed.

Trade-off: `scheduled` discounting (default; a holiday-shifted payment does not disturb later periods, as SEBI requires) versus `payment` (QuantLib's). `payment` exists for parity checks.

## 3. User Interface Design
`make ui`: Single-page UI: enter a bond and a yield or price; see prices, risk, remaining cash flows and a price-yield chart. `make run` is the batch CLI; `/price` and `/analyze` are the HTTP API.

## 4. System Architecture & Technical Approach
Model: dirty = sum CF_k (1+y/f)^-e_k, with e_k the cumulative day-count year fractions (ACT/ACT ICMA: exactly 1 per period); clean = dirty - accrued. For positive flows price is strictly decreasing and convex in y, so the yield is unique: Newton on ln(price) inside a bisection bracket, verified by repricing.
Pipeline: `dates` -> `daycount` -> `schedule` -> `core.compile` (scalar oracle) / `core.vcompile` (numpy) -> `core.{pricing,solver,risk,curve}` -> `engines.{scalar,batch,replay}`. Dates are touched only in compilation; after that, flat float arrays make pricing vectorised, rows bucketed by length. Replay reprices only ticked bonds. Typed errors only; no NaN.

## 5. Invariants, Concurrency & Edge Conditions
Hypothesis tests on random term sheets: I1 dirty = clean + accrued; I2 price-yield round trip; I3 strictly decreasing and convex; I7 unique yield or typed error; I8 par bond at par on coupon dates; I9 analytic risk vs finite differences; I10 byte-identical output across processes; I11 batch equals scalar. Concurrency: pure functions, no shared mutable state, so process-level sharding is safe; replay is single-writer, last write wins. Parity: QuantLib on 400 random bonds; Excel PRICE/YIELD values. Edge cases: leap days, settlement on a coupon date, zero coupon, negative and extreme yields, stubs, amortisation, ex-coupon, payment inside a holiday gap, a bond with no yield (refused). Adversarial: NaN/inf, bad encodings, negative face, reversed dates, price <= 0. 258 tests, 94% coverage.

## 6. Empirical Benchmarks & Performance Metrics
Environment: macOS arm64, Python 3.12.13, numpy 2.5.5, QuantLib 1.44, one process; seeded synthetic books, settlement 2026-12-07; medians of repeated trials with bootstrap 95% CIs (`bench/*.json`). 100,000 bonds: compile 0.57 s, price from yield 4.9M bonds/s, yield from price 288k/s. Ticks: 2.9-3.5M/s across stream types; a lone tick 3.7 us p50, 4.9 us p99. Versus QuantLib's Python API (payment basis, same 10,000 bonds, three runs): setup 1.2x faster, pricing 9.4-9.7x, yield 4.1x, end to end 1.5x. Prices agree to 1e-8 on 9,980 of 10,000 (204 unpriceable by QuantLib); the other 20 are one-period ICMA bonds where QuantLib contradicts its own ISMA formula.

## 7. Trade-Off Analysis & Scalability Limits
Calendar `IN` has the 15 NSE 2026 holidays only; other years fall back to weekends, flagged per result. Fixed-rate bonds only; ex-coupon is opt-in (`record_date_days`). Batch memory is N x longest schedule: one 100-year monthly bond makes a 100k book peak at 2.7 GB; books over 1 GiB raise `CapacityError` and `iter_books` prices length-grouped slices. At 10x (1M bonds) the bottlenecks are single-process compilation and memory; remedy: shard bonds across processes and cache compiled books. Elasticity (log-log OLS) has low R2 on the synthetic sample; its slope CI has 95% coverage in tests.

## 8. AI Assistance Audit Log
Tools: Claude (Sonnet and Opus, via Claude Code and claude.ai); QuantLib as independent oracle. Mistakes:
1. 30/360 first discount period. AI counted days directly (30 Mar to 31 Mar = 0); its test comment invented a QuantLib behaviour that hid it. An independent review found it; fix: (period days to end minus days to settlement)/360.
2. Solver stall returned a wrong yield silently. Hypothesis (I7) caught it; every yield is now verified by repricing, else a typed error.

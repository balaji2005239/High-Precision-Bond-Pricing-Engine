# bondpx - deterministic bond pricing engine

Prices fixed-rate bonds from term-sheet conventions (day counts, business-day rules, stubs,
amortisation), market quotes (yield / clean / dirty / Z-spread) and a zero curve. Returns clean and
dirty price, accrued interest, yield, duration, convexity, DV01, yield elasticity and Z-spread.
Also fits price elasticity of demand from RFQ data and replays market-data ticks with
incremental repricing. Same inputs always produce byte-identical outputs.

**Yubi Engineering Campus Challenge, Problem 1: High-Precision Bond Pricing Engine.**
Write-up (800 words max): [`SUBMISSION.md`](SUBMISSION.md).

## Results at a glance

| Metric | Result |
|---|---|
| Accuracy against QuantLib | 9,980 of 10,000 bonds agree to 1e-8 (the other 20 are explained, and 204 more QuantLib cannot price) |
| Batch pricing | 4.93M bonds/s on a 100,000-bond book; 9.4-9.7x QuantLib's per-bond API |
| Yield solving | 288k bonds/s; 4.1x QuantLib; round-trip error 2.7e-15 |
| Cash-flow setup | 175k bonds/s (0.57 s per 100k); 1.2x QuantLib, 1.5x end to end |
| Tick replay | 2.9-3.5M ticks/s; one tick takes 3.7 us (p50) and 4.9 us (p99) |
| Worst case (30-year monthly bonds) | 1.05M bonds/s, 368M discounted flows/s |
| Memory | 551 MiB for 100k bonds; a hostile 100-year bond gets a typed `CapacityError` or is priced in slices |
| Correctness | 403 tests pass with warnings as errors, 94% coverage, 11 invariants (I1-I11), byte-identical output |
| Reproducible | `make run` in about 10 s; Docker image built and run from the lockfile |

Measured on macOS arm64, one process, against QuantLib's Python API (not its C++ core). Full tables, environment and caveats: [Results](#results). How it works: [Architecture](#architecture-and-execution-flow). Why it is built this way: [Design decisions](#design-decisions-and-trade-offs).

## Run it (one command, ~10 s after install)

```bash
make run                       # prices data/samples (38 rows: 30 generated + 7 feature bonds + 1 deliberately bad row), writes out/results.{json,csv}
                               # settlement fixed at 2026-12-07 so output is reproducible; SETTLEMENT=today for live
make run DATA=path/to/folder SETTLEMENT=2026-12-07   # your own folder: termsheets.json|csv, quotes.json, curve.json and rfq.json|csv (optional)
                               # settlement is one date for the whole book: pass the SETTLEMENT your data needs (bonds issued after / maturing before it are rejected)
```

Needs `make` and `python3` only. If [uv](https://docs.astral.sh/uv/) is missing, `make run` first installs a pinned copy into `.tools/` (the CI job `fresh-machine` runs exactly that). Everything else (Python 3.12, exact dependency versions)
comes from the committed `uv.lock`; `make run` installs no dev tools. Or with Docker: `docker build -t bondpx . && docker run --rm bondpx` (UI: `docker run --rm -p 8000:8000 bondpx bondpx serve --host 0.0.0.0`).

| Command | What it does |
|---|---|
| `make test` | 403 tests: unit, QuantLib parity, Hypothesis property tests, adversarial inputs |
| `make bench-ql` | same bonds through QuantLib and bondpx, 3 full runs: speed per stage (median, 95% CI, run-to-run spread) and price agreement, writes `bench/ql_comparison.json` |
| `make bench` | 100k-bond throughput (median and 95% CI per stage), worst-case book, peak memory, 2M-tick replay under uniform/skewed/bursty streams with single-tick latency; writes `bench/results.json` with the environment |
| `make ui` | web UI at http://127.0.0.1:8000 (bond form, risk numbers, price-yield chart, cash flows) and the API: `POST /price`, `POST /analyze`, `GET /health` |
| `uv run bondpx price bond.json --yield 0.08 --settlement 2026-12-07` | one bond |

## Architecture and execution flow

```text
INPUTS (JSON or CSV)
+------------+  +----------+  +------------------+  +-----------------+
| termsheets |  |  quotes  |  | curve (optional) |  | rfq (optional)  |
+-----+------+  +----+-----+  +---------+--------+  +--------+--------+
      |              |                  |                    |
      +--------------+--------+---------+--------------------+
                              |
                              v
+------------------------------------------------------------------------+
| models + service                                                       |
| pydantic validation, JSON/CSV loaders, one typed error per rejected    |
| row (a bad row never stops the book)                                   |
+------------------------------------------------------------------------+
                 |                                     |
     ONE BOND (reference path)              WHOLE BOOK (fast path)
                 v                                     v
+--------------------------------+  +------------------------------------+
| schedule: backward roll,       |  | core.vcompile: numpy int64 date    |
| stubs, EOM, holidays           |  | math with its own roll (uses       |
| (uses dates, daycount)         |  | dates.calendar, daycount); falls   |
|                                |  | back to core.compile, tested       |
|                                |  | equal to it (I11)                  |
+--------------------------------+  +------------------------------------+
                 |                                     |
                 v                                     v
+--------------------------------+  +------------------------------------+
| core.compile (scalar oracle)   |  | BatchBook: N bonds as flat         |
| -> CashflowBlock: flat float64 |  | float64 arrays, rows bucketed by   |
| arrays, one bond               |  | schedule length, 1 GiB guard       |
+--------------------------------+  +------------------------------------+
                 |                                     |
                 v                                     v
+--------------------------------+  +------------------------------------+
| core.pricing/solver/risk/curve |  | engines.batch: the same maths on   |
| dirty = sum CF_k (1+y/f)^-e_k; |  | N x length arrays: price from      |
| Newton on ln(price), bracket;  |  | yield, yield from price, durations |
| every yield is repriced        |  |                                    |
+--------------------------------+  +------------------------------------+
                 |                                     |
                 v                                     v
+--------------------------------+  +------------------------------------+
| engines.scalar                 |  | engines.replay: incremental        |
| reference engine, one bond     |  | ticks on a BatchBook, last         |
| at a time                      |  | write wins                         |
+--------------------------------+  +------------------------------------+
                 |                                     |
                 +-------------------------------------+
                                    |
                                    v
+------------------------------------------------------------------------+
| INTERFACES AND OUTPUT                                                  |
| CLI (make run): service prices each bond with engines.scalar, then     |
|   cross-checks the book with engines.batch; fits elasticity on the     |
|   rfq file (own module, log-log OLS, 95% CI); times tick replay;       |
|   writes out/results.json and out/results.csv                          |
| HTTP API + web UI (make ui): /price and /analyze, engines.scalar       |
+------------------------------------------------------------------------+

VERIFIED BY: 403 tests, 94% coverage | Hypothesis invariants I1-I11 |
             QuantLib parity | adversarial inputs | byte-identical output |
             Docker check
```

What `make run` does, in order:

1. **Load and validate** (`models`, `service`): JSON or CSV in; every row is checked by pydantic, and a bad row is rejected alone with a field-named, typed error. The rest of the book still prices.
2. **Compile cash flows** (`dates`, `daycount`, `schedule`, `core.compile`, `core.vcompile`): this is the only place dates are touched. The schedule is rolled backward from maturity (stubs, EOM, holidays, amortisation), each flow gets its day-count exponent, and the result is flat float64 arrays. A scalar compiler is the reference (the oracle); a numpy compiler does the same for whole books and falls back to the scalar one for anything it does not recognise.
3. **Price and solve** (`core.pricing`, `core.solver`, `core.risk`, `core.curve`): array arithmetic only. Dirty price is the sum of CF_k (1+y/f)^-e_k. Yield from price uses Newton on ln(price) inside a bisection bracket, and every solved yield is repriced before it is returned.
4. **Engines** (`engines.scalar`, `engines.batch`, `engines.replay`): one bond at a time (reference), a whole book at once (numpy, rows grouped by schedule length), or incremental repricing of only the bonds that ticked.
5. **Output**: a table, `out/results.json` and `out/results.csv` (with per-bond warnings), a batch cross-check against the per-bond engine, the demand-elasticity fit from the RFQ file, and a tick-replay throughput line.

Rules the code keeps: dates never reach the pricing code; every failure is a typed `BondPXError` (no function returns NaN); identical input gives byte-identical output, tested across processes. More in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and [`docs/CONVENTIONS.md`](docs/CONVENTIONS.md).

## Results

All numbers come from `bench/results.json` (`make bench`) and `bench/ql_comparison.json` (`make bench-ql`), regenerated by the commands in the table above. Rates are medians of repeated trials after a warm-up; the CI is a seeded bootstrap 95% interval of the median and covers noise within one run only. CV is the coefficient of variation across trials.

### Test environment and data

| Item | Value |
|---|---|
| Machine | macOS 26.6.2 on arm64 (Apple Silicon laptop), one process |
| Software | Python 3.12.13, numpy 2.5.5, QuantLib 1.44 |
| Book | 100,000 seeded synthetic bonds (seed 1): 1-30 year tenors, all 7 day counts, annual to monthly coupons, coupon rates 0-12.5%, random calendars and business-day rules, quoted yields 4.5-14%; settlement 2026-12-07 |
| Worst-case book | 20,000 30-year monthly bonds, 350 cash flows each |
| QuantLib comparison | 10,000 bonds, same conventions, `payment` basis (204 more skipped: QuantLib cannot price them) |
| Tick replay | 2,000,000 ticks, three arrival patterns (uniform, skewed, bursty) |

### 1. Batch throughput (100,000 bonds)

| Stage | Median rate | 95% CI | Trials | CV |
|---|---|---|---|---|
| Compile cash flows | 175k bonds/s | 150k - 175k | 5 | 5.9% |
| Price from yield | 4.93M bonds/s | 4.89M - 4.99M | 20 | 3.6% |
| Yield from price (solver) | 288k bonds/s | 284k - 290k | 10 | 1.5% |
| Scalar reference, full pipeline | 13.7k bonds/s | - | - | - |

Compiling the whole book takes 0.571 s. Round-trip yield error (price, then solve, then compare): 2.7e-15.

### 2. Worst-case book (long schedules)

| Stage | Median rate | 95% CI | Trials | CV |
|---|---|---|---|---|
| Compile cash flows | 48k bonds/s | 47k - 48k | 3 | 0.6% |
| Price from yield | 1.05M bonds/s | 1.03M - 1.10M | 10 | 3.2% |
| Yield from price (solver) | 95k bonds/s | 94k - 96k | 5 | 0.5% |

Pricing throughput on this book is 368M discounted cash flows per second; the stored arrays take 106.8 MiB.

### 3. Tick replay (incremental repricing, 2M ticks)

| Arrival pattern | Throughput | Single tick p50 | p99 | p99.9 | max |
|---|---|---|---|---|---|
| Uniform (every bond equally likely) | 2.90M ticks/s | 3.75 us | 4.88 us | 9.33 us | 28.1 us |
| Skewed (Zipf: a few hot bonds) | 3.53M ticks/s | 3.67 us | 4.67 us | 10.71 us | 26.1 us |
| Bursty (quiet batches, bursts of 5k-20k) | 3.37M ticks/s | 3.75 us | 4.88 us | 13.0 us | 24.7 us |

| Batch latency | p50 | p99 | p99.9 | max |
|---|---|---|---|---|
| Uniform, batch of 1,000 ticks | 344 us | 380 us | 406 us | 546 us |
| Bursty, burst batch (5k-20k ticks) | 3.33 ms | 5.45 ms | 5.57 ms | 5.58 ms |
| Bursty, quiet batch (1-20 ticks) | 46 us | 77 us | 100 us | 867 us |

The replayed state equals a full reprice bit for bit under any batching (`tests/test_replay.py`).

### 4. Memory

| Case | Result |
|---|---|
| 100,000-bond book, stored arrays | 550.8 MiB |
| Peak while compiling and pricing it (traced) | 1107.9 MiB |
| One 100-year monthly bond added to a 100k book | peak about 2.7 GB unsliced; over the 1 GiB budget `CapacityError` is raised, and `iter_books` prices it in slices (about +0.57 GB, measured on the Linux VM) |

### 5. Against QuantLib (per-bond Python API, 3 full runs)

This compares QuantLib's per-bond Python API with a vectorised numpy batch engine, one process each. It is not a comparison with QuantLib's C++ core.

| Stage | QuantLib | bondpx | Speedup | 95% CI (last run) | Range over 3 runs |
|---|---|---|---|---|---|
| Setup (build cash flows) | 90k bonds/s | 110k bonds/s | 1.22x | 1.21x - 1.23x | 1.22x - 1.23x |
| Price from yield | 316k bonds/s | 2.98M bonds/s | 9.42x | 9.25x - 9.63x | 9.42x - 9.66x |
| Yield from price | 24k bonds/s | 98k bonds/s | 4.13x | 4.11x - 4.17x | 4.09x - 4.14x |
| End to end (setup + price) | 70k bonds/s | 106k bonds/s | 1.51x | 1.5x - 1.52x | 1.51x - 1.52x |

| Price agreement | Result |
|---|---|
| Clean price within 1e-8 | 9,980 of 10,000 bonds |
| Largest difference where they agree | 2.0e-12 |
| Disagreeing bonds | 20, all one-period ACT/ACT ICMA bonds where QuantLib's schedule counter contradicts its own ISMA formula; none unexplained |
| Yield round-trip error, bondpx / QuantLib | 3.8e-15 / 3.7e-15 |
| QuantLib solver failures | 0 |

### 6. Correctness evidence

| Check | Result |
|---|---|
| Test suite | 403 tests pass with warnings as errors; 94% line coverage; ruff and mypy clean |
| Invariants I1-I11 (mostly Hypothesis on random term sheets) | I1 dirty = clean + accrued; I2 price-yield round trip; I3 strictly decreasing and convex in yield; I4 accrued within bounds; I5 principal sums to face; I6 payment dates are business days; I7 unique yield or typed error; I8 par bond at par on coupon dates; I9 analytic risk equals finite differences; I10 byte-identical output across processes; I11 batch engine equals scalar engine. Where each lives: `tests/test_invariants.py` (I1-I4, I7-I10), `tests/test_schedule.py` (I5, I6), `tests/test_engines.py` (I11) |
| Precision | 50 seeded bonds repriced in 60-digit `Decimal` arithmetic (`tests/test_high_precision.py`): float64 price within 8e-15 relative, yield recovered from the exact price within 9e-13 |
| Parity | QuantLib on random bonds across day counts, frequencies and business-day rules; Excel PRICE/YIELD reference values |
| Adversarial inputs | NaN/inf, bad dates and encodings, negative face, price <= 0, hostile files and books: typed errors, never NaN or a traceback |
| Determinism | same input gives byte-identical results.json/csv across processes, locales and time zones |
| Docker | image builds and runs from the lockfile (log in `docs/evidence/docker_check.log`) |

## Design decisions and trade-offs

| Decision | Why | What it costs |
|---|---|---|
| **Compile once, price on flat arrays.** Dates exist only up to cash-flow compilation. | Pricing becomes vectorised array arithmetic; the same arrays serve scalar, batch and replay engines. | A compile step before any price, and memory for the arrays. |
| **A scalar oracle plus a numpy compiler.** | The simple compiler is the correctness anchor; the fast one is checked against it by property tests (batch equals scalar) and falls back to it for unusual bonds. | Two implementations to keep in step. |
| **float64, not Decimal.** | Vectorisable and fast; round-trip yield error is about 3e-15, far below any quoted precision. | Not bit-exact decimal arithmetic. |
| **Newton on ln(price) inside a bisection bracket, verified by repricing.** | Price is strictly decreasing and convex in yield, so the yield is unique; Newton on ln(price) converges in a few steps and the bracket guarantees it. | A solve that fails verification is a typed error rather than a number. |
| **Two discount bases.** `scheduled` (default) keeps a holiday-shifted payment from moving later periods, as SEBI requires; `payment` discounts at the actual payment date, as QuantLib does. | The default follows the Indian market rule; `payment` makes parity with QuantLib checkable. | On holiday-shifted bonds the default differs from QuantLib by up to about 0.04 per 100. Compare with `--basis payment`. |
| **Batch rows grouped by schedule length.** | A padded book wasted 91% of its work on zeros; grouping gave about 5x faster pricing. | Memory is N x longest schedule; over 1 GiB raises `CapacityError`, and `iter_books` prices length-grouped slices instead. |
| **One typed error per bad row.** | One bad row never stops a book; every rejection names the field. | The caller must read the rejected list, not just the results. |
| **Calendar `IN` holds the 15 NSE holidays of 2026 only.** | Only verified data is shipped; nothing is invented. | Other years adjust for weekends only, and every affected result carries a warning. |
| **Single process, pure functions.** | Deterministic, easy to reason about, no locks. | At 10x scale compilation is the bottleneck; the remedy is sharding bonds across processes and caching compiled books. |
| **Elasticity by log-log OLS with a 95% CI.** | The slope is the elasticity and the CI says how far to trust it. | R2 is low on the synthetic sample by construction; the tests check the CI covers the truth about 95% of the time. |
| **Fixed-rate bonds only.** | Keeps the formulation exact and testable. | No callable, floating or inflation-linked bonds. |

## Input formats

`termsheets.json` is a list of objects (or a CSV with the same column names; optional
`quote_type`/`quote_value` columns). Fields: `id, face, issue_date, maturity, coupon_rate,
frequency (1|2|4|12), day_count, calendar (NONE|WEEKENDS|IN), bdc, maturity_bdc, eom, stub,
amortization, record_date_days` (optional ex-coupon window; 15 = SEBI rule). Day counts: `THIRTY_360_US, THIRTY_E_360, ACT_360, ACT_365F, ACT_ACT_ISDA,
ACT_ACT_ICMA, ACT_ACT_INDIA`. `quotes.json` maps bond id to `{"type": "yield|clean_price|dirty_price|z_spread", "value": x}`.
Prices, accrued and risk are per 100 of face outstanding (market convention); each result also has
`settlement_amount` and `accrued_amount` in cash for the holding (price / 100 x `face` x outstanding fraction).
Bad rows are rejected individually with a typed, field-named error; the rest of the book still prices. Files may be UTF-8 with or without BOM; `run` exits 1 if nothing priced and 2 on unreadable input or an unwritable `--out`.
Day-count, business-day and calendar names accept common market spellings, ignoring case, spaces, slashes and hyphens (`30/360` = `THIRTY_360_US`, `30E/360`, `ACT/365` = `ACT_365F`, `Actual/360`, `ACT/ACT ISMA` = `ACT_ACT_ICMA`, `Modified Following`, calendar `MUMBAI` or `INDIA` = `IN`). A bare `ACT/ACT` is refused as ambiguous (ISDA, ICMA or India), and anything else unknown is a typed, field-named rejection. `rfq.csv|json` holds `price,quantity` rows; `data/samples/rfq.csv` is synthetic (made by `scripts/gen_samples.py`). Without an RFQ file `run` prints a clearly labelled synthetic demo instead.

**Discount basis.** The default is `scheduled` (a holiday-shifted payment does not move later periods' discount times). QuantLib prices on the actual payment date, so compare against it with `--basis payment`; the QuantLib agreement figures in `SUBMISSION.md` use that basis.

## Honest limits

* Calendar `IN` carries the 15 weekday NSE equity-segment holidays of **2026 only**, checked against NSE circular NSE/CMTR/71775 (12 Dec 2025). Other years behave like `WEEKENDS`, and every result whose payments fall in such a year carries a `warnings` note saying so (CLI, JSON/CSV, API, UI); later one-off closures and debt-segment/RBI-only holidays are not included.
* The shipped RFQ sample is synthetic and seeded; its prices come from the pricing engine. R2 is low by
  design (quotes stay near par, demand is noisy); tests check the slope's 95% CI covers the truth ~95% of
  the time. It is a method demo on synthetic data, not a market finding, and it is not causal: price and quantity are jointly determined. Nothing is claimed about real markets.
* Fixed-rate, bullet or scheduled-amortising bonds only; no callable/putable/floating (see SUBMISSION.md).
* Benchmarks are one process on one laptop, against QuantLib's Python API rather than its C++ core.
* The Docker image was built and run on Apple Silicon (arm64, Docker 29.10.1) on 2026-12-05, after the final code changes; `scripts/docker_check.sh` writes its log to `docs/evidence/docker_check.log` (committed). The CI job `docker-amd64` (GitHub Actions, ubuntu-24.04, amd64) builds the same image and runs it, and the job passed on commit b416d00.

`SUBMISSION.md` names the submitted commit in its header. A file cannot contain its own hash, so that hash is the commit just before the final one; the final commit changes only that header line.

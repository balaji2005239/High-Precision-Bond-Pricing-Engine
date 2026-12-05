# bondpx - deterministic bond pricing engine

Prices fixed-rate bonds from term-sheet conventions (day counts, business-day rules, stubs,
amortisation), market quotes (yield / clean / dirty / Z-spread) and a zero curve. Returns clean and
dirty price, accrued interest, yield, duration, convexity, DV01, yield elasticity and Z-spread.
Also fits price elasticity of demand from RFQ data and replays market-data ticks with
incremental repricing. Same inputs always produce byte-identical outputs.

**Yubi Engineering Campus Challenge, Problem 1: High-Precision Bond Pricing Engine.**
Write-up (800 words max): [`SUBMISSION.md`](SUBMISSION.md). Questions and live-change guide: [`docs/DEFENSE.md`](docs/DEFENSE.md), [`docs/CHANGE_MAP.md`](docs/CHANGE_MAP.md).

## Run it (one command, ~10 s after install)

```bash
make run                       # prices data/samples (38 rows: 30 generated + 7 feature bonds + 1 deliberately bad row), writes out/results.{json,csv}
                               # settlement fixed at 2026-12-07 so output is reproducible; SETTLEMENT=today for live
make run DATA=path/to/folder SETTLEMENT=2026-12-07   # your own folder: termsheets.json|csv, quotes.json, curve.json and rfq.json|csv (optional)
                               # settlement is one date for the whole book: pass the SETTLEMENT your data needs (bonds issued after / maturing before it are rejected)
```

Needs [uv](https://docs.astral.sh/uv/) only. Everything else (Python 3.12, exact dependency versions)
comes from the committed `uv.lock`; `make run` installs no dev tools. Or with Docker: `docker build -t bondpx . && docker run --rm bondpx` (UI: `docker run --rm -p 8000:8000 bondpx bondpx serve --host 0.0.0.0`).

| Command | What it does |
|---|---|
| `make test` | 258 tests: unit, QuantLib parity, Hypothesis property tests, adversarial inputs |
| `make bench-ql` | same bonds through QuantLib and bondpx, 3 full runs: speed per stage (median, 95% CI, run-to-run spread) and price agreement, writes `bench/ql_comparison.json` |
| `make bench` | 100k-bond throughput (median and 95% CI per stage), worst-case book, peak memory, 2M-tick replay under uniform/skewed/bursty streams with single-tick latency; writes `bench/results.json` with the environment |
| `make ui` | web UI at http://127.0.0.1:8000 (bond form, risk numbers, price-yield chart, cash flows) and the API: `POST /price`, `POST /analyze`, `GET /health` |
| `uv run bondpx price bond.json --yield 0.08 --settlement 2026-12-07` | one bond |

## Architecture and execution flow

![bondpx architecture and execution flow](docs/architecture.svg)

What `make run` does, in order:

1. **Load and validate** (`models`, `service`): JSON or CSV in; every row is checked by pydantic, and a bad row is rejected alone with a field-named, typed error. The rest of the book still prices.
2. **Compile cash flows** (`dates`, `daycount`, `schedule`, `core.compile`, `core.vcompile`): this is the only place dates are touched. The schedule is rolled backward from maturity (stubs, EOM, holidays, amortisation), each flow gets its day-count exponent, and the result is flat float64 arrays. A scalar compiler is the reference (the oracle); a numpy compiler does the same for whole books and falls back to the scalar one for anything it does not recognise.
3. **Price and solve** (`core.pricing`, `core.solver`, `core.risk`, `core.curve`): array arithmetic only. Dirty price is the sum of CF_k (1+y/f)^-e_k. Yield from price uses Newton on ln(price) inside a bisection bracket, and every solved yield is repriced before it is returned.
4. **Engines** (`engines.scalar`, `engines.batch`, `engines.replay`): one bond at a time (reference), a whole book at once (numpy, rows grouped by schedule length), or incremental repricing of only the bonds that ticked.
5. **Output**: a table, `out/results.json` and `out/results.csv` (with per-bond warnings), a batch cross-check against the per-bond engine, the demand-elasticity fit from the RFQ file, and a tick-replay throughput line.

Rules the code keeps: dates never reach the pricing code; every failure is a typed `BondPXError` (no function returns NaN); identical input gives byte-identical output, tested across processes. More in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and [`docs/CONVENTIONS.md`](docs/CONVENTIONS.md).

## Results

Measured on macOS arm64, Python 3.12.13, numpy 2.5.5, QuantLib 1.44, one process, seeded synthetic books, settlement 2026-12-07 (`bench/results.json`, `bench/ql_comparison.json`). Rates are medians of repeated trials with a seeded bootstrap 95% CI of the median.

**Throughput and latency**

| Workload | Result |
|---|---|
| Compile 100,000 bonds (cash-flow arrays) | 0.57 s (175k bonds/s) |
| Price from yield, 100,000 bonds | 4.93M bonds/s (95% CI 4.89M-4.99M) |
| Yield from price, 100,000 bonds | 288k bonds/s |
| Worst-case book (20k 30-year monthly bonds, 350 flows each) | 1.05M bonds/s priced, 368M discounted flows/s |
| Tick replay, 2M ticks (uniform / skewed / bursty) | 2.9M / 3.5M / 3.4M ticks/s |
| One tick, p50 / p99 / p99.9 | 3.7 / 4.9 / 13 microseconds |
| Burst of 5k-20k ticks, p50 / p99 | 3.3 ms / 5.5 ms |
| Memory, 100k-bond book | 551 MiB stored, about 1.1 GiB traced peak while compiling and pricing |

**Against QuantLib** (its per-bond Python API on the same 10,000 bonds, three full runs, `payment` basis; this is not a comparison with QuantLib's C++ core):

| Stage | Speedup (range over 3 runs) |
|---|---|
| Setup (build cash flows) | 1.22x-1.23x |
| Price from yield | 9.4x-9.7x |
| Yield from price | 4.1x |
| End to end (setup + price) | 1.51x-1.52x |

Prices agree to 1e-8 on 9,980 of 10,000 bonds (largest difference where they agree: 2e-12). 204 more bonds were skipped because QuantLib cannot price them. The other 20 are one-period ACT/ACT ICMA bonds where QuantLib's schedule counter contradicts its own ISMA formula; every disagreement is classified, none is unexplained.

**Correctness evidence**

| Check | Result |
|---|---|
| Test suite | 258 tests pass with warnings as errors; 94% line coverage; ruff and mypy clean |
| Invariants (Hypothesis, random term sheets) | dirty = clean + accrued; price-yield round trip; strictly decreasing and convex in yield; unique yield or typed error; par bond at par on coupon dates; analytic risk equals finite differences; byte-identical output across processes; batch engine equals scalar engine |
| Parity | QuantLib on random bonds across day counts, frequencies and business-day rules; Excel PRICE/YIELD reference values |
| Adversarial inputs | NaN/inf, bad dates and encodings, negative face, price <= 0, hostile files and books: typed errors, never NaN or a traceback |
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
Day-count and business-day names are exact tokens (e.g. `ACT_ACT_ICMA`, `FOLLOWING`). `rfq.csv|json` holds `price,quantity` rows; `data/samples/rfq.csv` is synthetic (made by `scripts/gen_samples.py`). Without an RFQ file `run` prints a clearly labelled synthetic demo instead.

**Discount basis.** The default is `scheduled` (a holiday-shifted payment does not move later periods' discount times). QuantLib prices on the actual payment date, so compare against it with `--basis payment`; the QuantLib agreement figures in `SUBMISSION.md` use that basis.

## Honest limits

* Calendar `IN` carries the 15 weekday NSE equity-segment holidays of **2026 only**, checked against NSE circular NSE/CMTR/71775 (12 Dec 2025). Other years behave like `WEEKENDS`, and every result whose payments fall in such a year carries a `warnings` note saying so (CLI, JSON/CSV, API, UI); later one-off closures and debt-segment/RBI-only holidays are not included.
* The shipped RFQ sample is synthetic and seeded; its prices come from the pricing engine. R2 is low by
  design (quotes stay near par, demand is noisy); tests check the slope's 95% CI covers the truth ~95% of
  the time. Nothing is claimed about real markets.
* Fixed-rate, bullet or scheduled-amortising bonds only; no callable/putable/floating (see SUBMISSION.md).
* Benchmarks are one process on one laptop, against QuantLib's Python API rather than its C++ core.
* The Docker image was built and run on Apple Silicon (arm64, Docker 29.10.1) on 2026-12-05, after the final code changes; `scripts/docker_check.sh` writes its log to `docs/evidence/docker_check.log` (committed). Not tested on amd64.

`SUBMISSION.md` names the submitted commit in its header. A file cannot contain its own hash, so that hash is the commit just before the final one; the final commit changes only that header line.

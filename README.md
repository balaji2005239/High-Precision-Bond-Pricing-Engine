# bondpx - deterministic bond pricing engine

Prices fixed-rate bonds from term-sheet conventions (day counts, business-day rules, stubs,
amortisation), market quotes (yield / clean / dirty / Z-spread) and a zero curve. Returns clean and
dirty price, accrued interest, yield, duration, convexity, DV01, yield elasticity and Z-spread.
Also fits price elasticity of demand from RFQ data and replays market-data ticks with
incremental repricing. Same inputs always produce byte-identical outputs.

## Run it (one command, ~10 s after install)

```bash
make run                       # prices data/samples (38 rows: 30 generated + 7 feature bonds + 1 deliberately bad row), writes out/results.{json,csv}
                               # settlement fixed at 2026-12-07 so output is reproducible; SETTLEMENT=today for live
make run DATA=path/to/folder   # your own folder: termsheets.json|csv, quotes.json, curve.json (optional)
```

Needs [uv](https://docs.astral.sh/uv/) only. Everything else (Python 3.12, exact dependency versions)
comes from the committed `uv.lock`. Or with Docker: `docker build -t bondpx . && docker run --rm bondpx` (UI: `docker run --rm -p 8000:8000 bondpx bondpx serve --host 0.0.0.0`).

| Command | What it does |
|---|---|
| `make test` | 250 tests: unit, QuantLib parity, Hypothesis property tests, adversarial inputs |
| `make bench-ql` | same bonds through QuantLib and bondpx, 3 full runs: speed per stage (median, 95% CI, run-to-run spread) and price agreement, writes `bench/ql_comparison.json` |
| `make bench` | 100k-bond throughput (median and 95% CI per stage), worst-case book, peak memory, 2M-tick replay under uniform/skewed/bursty streams with single-tick latency; writes `bench/results.json` with the environment |
| `make ui` | web UI at http://127.0.0.1:8000 (bond form, risk numbers, price-yield chart, cash flows) and the API: `POST /price`, `POST /analyze`, `GET /health` |
| `uv run bondpx price bond.json --yield 0.08 --settlement 2026-12-07` | one bond |

## Input formats

`termsheets.json` is a list of objects (or a CSV with the same column names; optional
`quote_type`/`quote_value` columns). Fields: `id, face, issue_date, maturity, coupon_rate,
frequency (1|2|4|12), day_count, calendar (NONE|WEEKENDS|IN), bdc, maturity_bdc, eom, stub,
amortization, record_date_days` (optional ex-coupon window; 15 = SEBI rule). Day counts: `THIRTY_360_US, THIRTY_E_360, ACT_360, ACT_365F, ACT_ACT_ISDA,
ACT_ACT_ICMA, ACT_ACT_INDIA`. `quotes.json` maps bond id to `{"type": "yield|clean_price|dirty_price|z_spread", "value": x}`.
Prices, accrued and risk are per 100 of face outstanding (market convention); each result also has
`settlement_amount` and `accrued_amount` in cash for the holding (price / 100 x `face` x outstanding fraction).
Bad rows are rejected individually with a typed, field-named error; the rest of the book still prices.

## Honest limits

* Calendar `IN` carries the 15 weekday NSE equity-segment holidays of **2026 only**, checked against NSE circular NSE/CMTR/71775 (12 Dec 2025). Other years behave like `WEEKENDS`, and every result whose payments fall in such a year carries a `warnings` note saying so (CLI, JSON/CSV, API, UI); later one-off closures and debt-segment/RBI-only holidays are not included.
* Demand-elasticity data is synthetic and seeded; RFQ prices come from the pricing engine. R2 is low by
  design (quotes stay near par, demand is noisy); tests check the slope's 95% CI covers the truth ~95% of
  the time. Nothing is claimed about real markets.
* Fixed-rate, bullet or scheduled-amortising bonds only; no callable/putable/floating (see SUBMISSION.md).
* The Docker image was built and run on Apple Silicon (arm64, Docker 29.10.1) on 2026-12-05, after the final code changes; `scripts/docker_check.sh` writes its log to `docs/evidence/docker_check.log` (committed). Not tested on amd64.

Design, invariants, benchmarks and the AI audit log: `SUBMISSION.md`, `docs/`. Where a changed
requirement lands in the code, and two worked changes: `docs/CHANGE_MAP.md`.

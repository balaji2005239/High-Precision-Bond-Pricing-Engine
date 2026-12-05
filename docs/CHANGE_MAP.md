# Change map: where a modified constraint lands, and what proves it

Use this in a live session. For each likely change: the files and functions to touch, the tests that already
guard it, and what to add. Rule of thumb: **change the scalar path first** (it is the oracle). The numpy batch
compiler (`core/vcompile.py`) falls back to it for anything it does not recognise, so new behaviour is
correct immediately and fast once the vector version is added. Then run `uv run pytest -W error`.

## The pipeline (where things live)
```
models/termsheet.py   validation (pydantic): every field, its range, cross-field rules
dates/                arith.py (month shifts, EOM), calendar.py (BDC, calendars, holiday JSON)
daycount/conventions.py   DayCount enum + year_fraction()          <- single entry point
schedule/generator.py     backward roll, stubs, amortisation, pay-date adjustment, calendar warnings
core/compile.py       term sheet + settlement -> CashflowBlock (scalar ORACLE; accrued, ex-coupon, exponents)
core/vcompile.py      same, numpy, many bonds; falls back to compile.py when unsure (_Bad)
core/pricing.py, solver.py, risk.py, curve.py   price/yield/risk on arrays only
engines/scalar.py (price_bond, quote dispatch) | engines/batch.py (BatchBook, buckets, memory budget)
engines/replay.py (ticks) | service.py + cli.py + api/app.py + api/static/index.html (I/O)
```

## Likely changes

| Ask | Touch | Already guarded by | Add |
|---|---|---|---|
| New payment frequency (e.g. every 2 months) | `models/termsheet.py` `frequency: Literal[...]`; UI `<select id="freq">`; QuantLib freq maps (`tests/test_quantlib_parity.py` `FREQ`, `bench/ql_compare.py` `_FREQ`) | all schedule maths uses `12 // frequency`; property tests; vector-vs-scalar test | a parity case. **Drill 1 below.** |
| New day count | `daycount/conventions.py`: enum + branch in `year_fraction`; optional vector branch in `vcompile._yf_vec` | invariants and vector-vs-scalar property tests pick it up once it is in `tests/conftest.py` `ALL_CONVENTIONS` / `QL_CONVENTIONS` | QuantLib mapping in the parity test's `dc` dict; UI `DAYCOUNTS`. **Drill 2 below.** |
| Tighter/looser yield tolerance | `core/solver.py` `RESIDUAL_RTOL` (batch imports it; one constant) | I2 round trip, I7, I11 | nothing; check `bench` still converges |
| Ex-coupon window rule (e.g. business days, not calendar days) | `core/compile.py` `is_ex()` (one function); `models/termsheet.py` field | `tests/test_ex_coupon.py`, QuantLib `exCouponPeriod` parity | map the new rule onto QuantLib's `exCouponCalendar` / convention arguments in `build_ql` |
| Ex-coupon accrued convention (e.g. accrued 0 instead of negative) | `core/compile.py` branch `elif ex_j:` | `test_clean_price_is_continuous_across_the_record_date` fails on purpose | say why: clean price would jump by a coupon; QuantLib parity would break |
| Add a holiday year | `dates/holidays_IN.json`: dates + `verified_years` (cite the circular) | `test_calendar_coverage.py`; parity uses the same JSON via `BespokeCalendar` | a test for one new holiday; the warning for that year disappears by itself |
| New calendar (e.g. RBI settlement) | new `holidays_XX.json`; `dates/calendar.py` `get_calendar` + `verified_years`; `models/termsheet.py` `_calendar_known`; `vcompile._CAL_CODE` and `_is_bd` | calendar tests, vector-vs-scalar property test (add the code to its strategy) | QuantLib `BespokeCalendar` from the JSON |
| New business-day rule (e.g. Nearest) | `dates/calendar.py` `BDC` + `adjust`; `vcompile._BDC_CODE` + `_adjust` (or let it fall back) | schedule tests, property tests | parity mapping `BDC_MAP` |
| New quote type (e.g. discount margin, price in % of face) | `models/termsheet.py` `Quote.type`; `engines/scalar.py` `price_bond` dispatch | adversarial tests for unknown types | a round-trip test |
| Continuous or simple compounding instead of street | `core/pricing.py` (`dirty_from_yield`, `dirty_and_slope`), `core/risk.py`, `engines/batch.py` `_dirty`/`_newton` (same formula, keep in step) | I3 monotone/convex, I9 finite differences, I11 batch = scalar | QuantLib `ql.Continuous` in parity |
| Round cash amounts to paise | at the output only (`PriceResult.as_dict`, CLI/CSV); never inside the solver | I1 dirty = clean + accrued would break if rounded inside | a rounding test |
| Bigger books / less memory | `engines/batch.py` `DEFAULT_MAX_BYTES`, `iter_books` | `tests/test_memory_guard.py` | nothing |
| Floating-rate coupons | out of scope: coupons depend on a forward curve, so `compile` would need a curve and the single-yield solver no longer applies. Explain the design: a `CouponModel` that fills `cf` per period from a curve, pricing by discount margin over the curve (`core/curve.py` already solves a spread). | - | - |

## Drill 1 (about 10 min): add a bimonthly frequency (6 payments a year)
Verified in a scratch copy on 2026-12-05.
1. `src/bondpx/models/termsheet.py`: `frequency: Literal[1, 2, 4, 6, 12] = 2`.
2. `src/bondpx/api/static/index.html`: add `<option>6</option>` to `#freq`.
3. `tests/test_quantlib_parity.py` `FREQ` and `src/bondpx/bench/ql_compare.py` `_FREQ`: `6: "Bimonthly"`.

Why nothing else changes: every schedule and ICMA computation uses `12 // frequency` (= 2 months).
Result: full suite green; 278 of 278 random bimonthly bonds match QuantLib to 1e-8; the vector compiler
handles them on the fast path with zero mismatches. Before step 1 the input is refused with
`ValidationError ... frequency: Input should be 1, 2, 4 or 12` (typed, field-named).

## Drill 2 (about 20 min): add the NL/365 day count ("no leap": 29 Feb is not counted)
Verified in a scratch copy on 2026-12-05.
1. `src/bondpx/daycount/conventions.py`: `NL_365 = "NL_365"` in `DayCount`; a helper
   `_no_leap_serial(d) = d.day + MONTH_OFFSET[d.month-1] + 365*d.year - (1 if 29 Feb else 0)`; in
   `year_fraction`: `if dc is DayCount.NL_365: return (serial(d2) - serial(d1)) / 365.0`.
2. `tests/conftest.py`: add `DayCount.NL_365` to `QL_CONVENTIONS` (property tests, invariants and the
   vector-vs-scalar test now generate NL/365 bonds).
3. `tests/test_quantlib_parity.py` `build_ql` dc map: `DayCount.NL_365: lambda: ql.Actual365Fixed(ql.Actual365Fixed.NoLeap)`.
4. Optional speed: `src/bondpx/core/vcompile.py` `_yf_vec`: the same serial on numpy arrays
   (`_civil_from_days` gives y, m, d).

Result: 258 tests green at the time of writing (one new parity case appears from the parametrisation). Without step 4 the vector
compiler sends all 1,413 test bonds to the scalar compiler (correct, slower); with it 1,409 take the fast path,
zero mismatches. Point to make: the fallback design means a new convention is never wrong, only slower,
until its vector version exists.

## If something breaks live
* A property test fails: Hypothesis prints the smallest failing term sheet. Paste it into a unit test first.
* A parity test fails: decide whether it is our bug or a documented convention difference
  (`docs/CONVENTIONS.md`, "Known QuantLib differences"). Never widen a tolerance to make it pass.
* `CapacityError` on a big book: use `engines.iter_books` / `dirty_from_yields_sliced`.

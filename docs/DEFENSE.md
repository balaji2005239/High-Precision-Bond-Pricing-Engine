# Defense sheet: likely questions and straight answers

Numbers are from `bench/*.json` (Apple Silicon Mac, macOS arm64, Python 3.12.13, one process) and the test suite (258 tests,
94% line coverage). Where something is a choice or a limit, the answer says so; say the same in the room.

## A. The 60-second pitch
Deterministic fixed-rate bond pricer. Term sheet + settlement + quote (yield, clean, dirty or Z-spread) gives
clean/dirty/accrued, yield, Macaulay/modified duration, convexity, DV01, yield elasticity, Z-spread. Same code
prices one bond (scalar reference) or 100k (numpy batch). Correctness is argued three ways: property tests of
invariants, parity with QuantLib on random bonds, and published reference values (Excel PRICE/YIELD, the SEBI
circular example). Honest limits are written down.

## B. Pricing and numerics
**Q. What exactly do you compute?** Dirty = sum CF_k (1 + y/f)^(-e_k). Exponent of the first flow is
f x year-fraction(settlement, end of current period); each later flow adds f x year-fraction(period). With
ACT/ACT ICMA a regular period adds exactly 1. Clean = dirty - accrued; accrued = 100 x coupon x year-fraction
(period start, settlement).

**Q. Why is the yield unique?** For positive cash flows, price is strictly decreasing and convex in y (every
term is). A strictly monotone function crosses a target price at most once. I never assume this blindly: the
solver brackets the root and verifies the answer by repricing.

**Q. Why Newton on ln(price)?** Plain Newton on price needed 200+ iterations for a 15-year monthly bond (137
flows), found by the 100k benchmark. ln(price) is much closer to linear in y, so it converges in a handful of
steps. Newton stays inside a bisection bracket, so a bad step cannot escape.

**Q. How do you know a returned yield is right?** Every result is repriced; accepted only if the relative
residual is under 1e-8, otherwise a typed `ConvergenceError`/`PricingError`. Never a silent wrong number, never NaN.

**Q. Floats, not Decimal? Title says "high precision".** Float64. Round-trip yield error is about 3e-15 and
prices match QuantLib to 2e-12 where conventions agree. The contract is price tolerance 1e-8 relative, stated
openly. I did not build a Decimal path: it would be slower and, at this tolerance, not more correct. If a
desk needs paise-exact rounding of cash amounts, that is a rounding rule at the output, not a solver issue.

**Q. Overflow near the compounding limit (y <= -f)?** Found by Hypothesis (AI bug #1). Exponentials go through
`safe_exp` and a non-finite price raises `PricingError`.

**Q. Why yield elasticity = -ModDur x y?** It is d ln P / d ln y. Checked against finite differences (I9).

**Q. Z-spread?** Constant spread over a zero curve (continuous compounding, ACT/365F time, linear in z*t between
pillars, flat beyond), solved on the same bracketed monotone solver.

## C. Conventions
**Q. Which day counts?** 30/360 US (bond basis), 30E/360, ACT/360, ACT/365F, ACT/ACT ISDA, ACT/ACT ICMA, and
ACT/ACT India (actual days over 366 if 29 Feb lies in the period, else 365).

**Q. Two discount bases, why?** `scheduled` (default) chains exponents over unadjusted accrual periods, so a
holiday that postpones one payment does not perturb later periods, which is what the SEBI circular says.
`payment` chains over adjusted payment dates, which is what QuantLib does; the parity suite uses it.
Both exist so the difference is visible and tested, not hidden.

**Q. What does SEBI say you implemented?** Coupon on a holiday is paid next working day; maturity on a holiday
is paid the previous working day; later coupon dates are not shifted. The golden file `data/samples/golden_sebi.json`
comes from the circular's example.

**Q. Holiday calendar?** `IN` holds the 15 weekday NSE equity-segment holidays of 2026 only (NSE circular
71775). Other years fall back to weekends-only, and not silently: every result whose remaining payments touch an
unverified year carries a warning naming the years (CLI, JSON/CSV, API, UI). Debt-segment/RBI-only closures are
not included. I chose to say so rather than invent data.

**Q. Ex-coupon / record date?** Opt-in (`record_date_days`). The 15-day rule is from the NSE circular of 10 Sep
2024 quoting the SEBI amendment. Inside the window the payment goes to the seller, so it leaves the buyer's cash
flows and accrued goes negative (minus the coupon for the days left in the period). That agrees with QuantLib's own
`exCouponPeriod` option to 1e-8 on random bonds of every frequency. The comparison found a real bug: I only
checked the current period's payment, but with a 31-day window and a 28-day February period the NEXT coupon is ex
too; QuantLib drops it, I kept it (dirty price 0.92 too high). Fixed. One documented difference: settling exactly
on the first day of a period whose payment is already ex, QuantLib says accrued 0 (its period-start check runs
first) and its clean price jumps by a whole coupon for that day; I keep minus the full coupon so clean is
continuous. Be honest that no SEBI/NSE text prescribes the ex-period accrued: the evidence is QuantLib, not a rule.

**Q. Paid-before-period-end bug?** With PRECEDING-type rules a coupon can be paid before its accrual period
ends. Accrued was overstated (3.09 instead of 0). Found when real holiday data entered the parity test; fixed
with the `paid_early` rule.

## D. Verification
**Q. How do you know it is correct?** (1) Hypothesis properties I1-I11: dirty = clean + accrued; price-yield
round trip; strictly decreasing and convex; accrued bounds; unique yield or typed error; par bond at par on
coupon dates; analytic duration/convexity vs finite differences; byte-identical output across processes; batch
= scalar. (2) QuantLib parity on 400 random bonds per run (3,000 checked once), plus 9,980 of 10,000 in the benchmark. (3) Excel reference
values, SEBI golden file, edge cases, adversarial inputs.

**Q. On which basis do you match QuantLib?** The `payment` basis (QuantLib discounts at the actual payment date); the benchmark and the 9,980/10,000 figure use it. The default `scheduled` basis differs from QuantLib by up to about 0.04 per 100 on holiday-shifted bonds on purpose (SEBI: a shifted payment does not move later periods). Run `--basis payment` to compare.

**Q. Disagreements with QuantLib?** 20 of 10,000 benchmark bonds, all one-period ACT/ACT ICMA bonds where
QuantLib's schedule-based counter ignores the reference period its own coupon reports; QuantLib's plain ISMA
formula with that period gives our number. 204 more generated bonds were skipped because QuantLib itself cannot
price them (its ISMA counter raises). Other differences (ICMA stub quasi-dates, EOM on business days) are excluded from the parity test only with a formula-level check or a cited example
(`docs/CONVENTIONS.md`).

**Q. Was it always that clean?** No, and this is the most important story. Until the independent review, the
report said 9,910 of 10,000 agree and 54 of the 90 others were a "documented 30/360 convention difference".
That label came from a test comment, written by the AI, claiming QuantLib counts 30 Mar -> 31 Mar as one day.
It returns 0. The exclusion hid a real bug: for 30/360 the time to the next coupon must be "period days minus
accrued days" (56) not a direct count (57), because 30/360 is not additive. Fixed, the false exclusion
deleted, and every remaining exclusion re-checked; that re-check found a second, smaller ICMA bug. Lesson:
an exclusion is a claim and needs evidence.

**Q. What bugs did the process find?** Two are in `SUBMISSION.md` section 8; more: overflow near the compounding limit, silent
wrong yield on solver stall, slow Newton, ICMA reference-period error, accrued after early payment, loaders
crashing on bad CSV amortisation JSON or a non-object entry, a second ex-coupon payment ignored when a long
record window spans two periods (found against QuantLib), a StopIteration when settling between a weekend
maturity and its rolled payment date (found by the property test of the vector compiler), and more.

**Q. Is the AI trusted?** No. Nothing counts as correct on the AI's say-so: numbers are checked against
QuantLib, invariants on random inputs, and the circular. The audit log lists where the AI was wrong and how it
was caught.

**Q. Coverage?** 94% lines, 258 tests, warnings are errors in CI, mypy and ruff clean. Weakest: parts of `cli.py`
(error branches) and `vcompile.py` fallbacks.

## E. Performance
**Q. Numbers?** Medians of repeated trials with a seeded bootstrap 95% CI (`bench/stats.py`). 100k bonds:
compile 0.57 s, price from yield 4.9M bonds/s, yield from price 288k bonds/s. Worst-case book
(20k 30-year monthly bonds, 350 flows each): about 1.05M bonds/s, i.e. about 368M discounted flows per second.
Against QuantLib's Python API on the same 10,000 bonds, three full runs: setup 1.2x faster, pricing 9.4-9.7x,
yield solving 4.1x, end to end 1.5x.

**Q. Why ranges, not one number with a CI?** Each run's CI covers noise inside that run. Across runs on the
earlier Linux VM the pricing speedup moved between 10x and 14x, outside the single-run CIs, because both sides
finish in milliseconds; on the Mac it was tighter (9.4-9.7x). So `bench-ql` runs the whole comparison three times and reports the spread; I quote the range.

**Q. Is that a fair comparison?** It is QuantLib's per-bond Python API against a vectorised numpy engine, not
its C++ core and not a batched QuantLib. Say that first. A laptop, one process, not tuned hardware.

**Q. Biggest single speed-up?** Padding. A book is padded to its longest schedule: 361 slots for 34 real flows
on average, so 91% of the multiply-and-exp work was on zeros. The clue was the worst-case benchmark pricing as
fast as the normal book. Grouping rows by real length (`BatchBook.buckets`, computed once per book) took
pricing from 849k (Linux VM, before) to about 4.3M (VM) / 4.9M (Mac) bonds/s; a test checks the result equals the plain full-width formula to 4e-15.

**Q. Where was it slow, what did you do?** My first setup path (pure-Python dates) was 4x slower than QuantLib.
The comparison exposed it. I rewrote it as numpy integer-date arithmetic (`core/vcompile.py`), kept the scalar
compiler as the oracle, hand anything unusual (amortisation, long stubs, ex-coupon, near maturity, errors) back
to it, and proved equality with randomized and Hypothesis tests plus a 4,884-comparison stress run. A first
parallel timing of 78k bonds/s was a cache artefact (forked workers inherited the warm cache); I discarded it.

**Q. What breaks at 10x (1M bonds), or with a hostile book?** Memory, not time. Batch arrays are N x longest
schedule x 16 bytes, so one 100-year monthly bond (877 remaining flows) lifts a 100k book from 0.55 GB to 2.7 GB.
A book over the 1 GiB budget is refused with a typed `CapacityError` naming the size. `iter_books` groups bonds
by schedule length into slices under the budget; on that book (measured on the Linux VM) it takes 0.83 s and +568 MiB versus 3.0 s and
+2.7 GB unsliced. Be precise: the budget bounds the stored arrays per slice; temporaries during compile and
pricing make the working peak about 2-3x the budget. Cash flows are bit-identical to the unsliced book; prices
agree to about 3e-16 relative (numpy sums rows of a different padded width in a different order). At 1M bonds
setup is linear (about 0.57 s per 100k), so roughly 6 s, not measured.

**Q. Why not Rust/numba?** Numba was an unused optional extra; I removed it rather than ship dependencies the
project does not use. Python plus numpy meets the throughput needed and keeps the oracle readable.

## F. Elasticity and replay
**Q. R2 is 0.05. Is the model useless?** R2 is low by construction: RFQ quotes stay within about 3% of par
while demand is noisy; the data-generating process itself allows R2 = 0.05 (`expected_r_squared`). Judge the
slope: -1.81 versus a true -1.80, 95% CI [-2.50, -1.13], and tests show the CI covers the truth about 95% of
the time and narrows like 1/sqrt(n).

**Q. Is it real data?** The shipped `data/samples/rfq.csv` is synthetic and seeded; prices come from the pricing engine. `bondpx run` fits any `rfq.csv|json` (price, quantity) in the data folder, and labels its fallback demo as synthetic. Nothing is claimed about real markets; real RFQs would need endogeneity handling (price and demand are set together).

**Q. Tick replay?** Only the bonds that ticked are repriced, from pre-compiled arrays. Three workloads
(`tick_stream`): uniform; skewed (Zipf: the top 1% of bonds take most ticks, so a batch repeats the same bond
many times); bursty (quiet batches of 1-20 ticks with bursts of 5k-20k). Throughput 2.9-3.5M ticks/s. A lone
tick: 3.7 us p50, 4.9 us p99, about 13 us p99.9. A burst of 5k-20k ticks: about 3.3 ms p50, 5.5 ms p99.

**Q. Did your earlier replay numbers hold up?** No, and say so. I used to report "1.3 us per tick": that was a
batch of 1,000 divided by 1,000, i.e. amortised throughput, not latency. Measured properly a single tick took
12 us (Python call overhead, not the maths); a single-tick fast path brought it to 4.2 us. The same review found
that repeated ticks for one bond inside a batch relied on numpy's unspecified order for repeated indices; it is
now explicit last-write-wins, and the test proves replayed state equals a full reprice bit for bit whether the
stream is applied in bursts, one giant batch, or one tick at a time.

## G. Engineering
**Q. Determinism?** Pinned dependencies (uv.lock, exact versions), `PYTHONHASHSEED=0` in Docker, no wall-clock
or randomness in results, invariant I10 compares output bytes across processes.

**Q. Reproducible run?** `make run` (uv only) or `docker build -t bondpx . && docker run --rm bondpx`, under a
minute. Docker was built and run on Apple Silicon (arm64); not tested on amd64.

**Q. Error handling?** Typed errors only (`ValidationError`, `ScheduleError`, `PricingError`,
`ConvergenceError`, `CapacityError` for an over-budget batch); one bad row is rejected with a field-named message and the rest of the book still prices.

**Q. Did you overfit to samples?** Sample data is generated by a seeded script, not tuned; nothing is hard-coded
per bond; parity and property tests use fresh random bonds.

## G2. Live changes
**Q. We want X changed now. Where does it go?** Open `docs/CHANGE_MAP.md`. Principle: change the scalar
compiler first; it is the oracle and the numpy compiler falls back to it for anything it does not recognise, so a
new convention is correct immediately and only slower until its vector version is added. Then run the suite;
the property tests generate the new case automatically once it is in `tests/conftest.py`. Two changes were
rehearsed end to end: a bimonthly frequency (3 one-line edits, 278/278 QuantLib matches) and the NL/365 day count
(enum + one branch; QuantLib's `Actual365Fixed.NoLeap` agrees; 1,409/1,413 on the fast path after the optional
vector branch). Never widen a tolerance to make a failing test pass.

## H. Hard questions, short answers
* **Concurrency, threads, the GIL?** Pricing is pure functions over immutable arrays: no shared mutable state, no locks. numpy releases the GIL inside array kernels but the engine is one process; scaling out is sharding bonds across processes (results are order-independent per bond). Replay is single-writer; duplicate bond indices in a batch are explicit last-write-wins.
* **Big-O?** Compile O(N x flows) once; price from yield O(N x W) with W the padded width (length buckets keep W near each bond's own length); yield solve O(N x W x iterations) with a bisection bracket guaranteeing convergence; one replayed tick O(flows of that bond). Replay memory is the compiled arrays, O(N x W).
* **Where are I5 and I6?** They are the schedule invariants in `tests/test_schedule.py`: I5 principal repayments sum to face, I6 payment dates are business days unless the rule is UNADJUSTED. SUBMISSION.md lists only the pricing invariants (I1-I4, I7-I11) to stay within the word cap.
* **What is the weakest part?** 2026-only holiday data (flagged on every affected result, but still missing), and the QuantLib speed comparison being Python API vs
  numpy rather than like for like.
* **What would you do with another week?** Process the book in slices for 1M bonds; a Rust or numba kernel for the
  schedule roll; source debt-segment holidays for more years; real RFQ data.
* **What did you not build?** Callable/putable, floating, inflation-linked bonds; curve bootstrapping; multi-
  currency.
* **What was your own contribution versus the AI's?** Be specific and honest: decisions on conventions, what to
  verify and how, which numbers to publish, reading the circular; the AI drafted most code and the audit log
  records where it was wrong. Do not claim more than that.

# Conventions and formulas

**Dirty price per 100 outstanding** = sum over future flows of `CF_k * (1 + y/f)^(-e_k)`.
Clean = dirty - accrued. Accrued = `100 * coupon * tau(period start, settlement)` using the bond's day count.

**Exponents.** First flow: `e = f * tau(settlement, end of current accrual period)`. Each later flow adds
`f * tau(period)`. ACT/ACT ICMA gives exactly 1 per regular period. A coupon due but unpaid at
settlement (a payment gap: coupon date on a weekend, paid Monday) stays in the buyer's flows and is also
in the accrued, so the clean price does not jump by a coupon. `scheduled` basis: the due coupon has exponent
0 and accrued = due coupon + days accrued in the new period (continuous clean price). `payment` basis: the due
coupon is discounted to its actual payment date and accrued = the due coupon alone, exactly as QuantLib.

**Discount bases.** `scheduled` chains over unadjusted accrual periods (default; a holiday that
postpones a payment does not disturb later periods, per SEBI). `payment` chains over adjusted
payment dates (QuantLib's behaviour; used by the parity tests).

**Day counts.** 30/360 US (= ISDA Bond Basis), 30E/360, ACT/360, ACT/365F, ACT/ACT ISDA,
ACT/ACT ICMA (Rule 251, quasi-coupon reference periods, also across multiple notional periods),
ACT/ACT India (actual days / 366 if 29 Feb lies in [d1, d2), else 365).

**Schedule.** Rolled backward from maturity, anchored on the maturity day, short first stub,
optional end-of-month rule, amortisation as fractions of original face repaid on coupon dates.
`LONG_FIRST` is rejected with ICMA.

**Yield solver.** Price is strictly decreasing and convex in yield for positive flows, so the yield is
unique. Newton on ln(price) inside a bracket, bisection when a step leaves it, result accepted only if
it reprices within 1e-8 relative. Otherwise `PricingError` / `ConvergenceError`.

**Risk.** Macaulay D = sum(t_k PV_k)/P; modified D = D / (1 + y/f); convexity and DV01 analytic;
yield elasticity = d ln P / d ln y = -D_mod * y. Checked against finite differences (I9).

**Zero curve.** Continuous compounding, ACT/365F time, linear in z*t between pillars, flat beyond
the ends. Z-spread solved on the same bracketed solver.

**First discount period for 30/360.** 30/360 day counts are not additive across sub-periods, so the time
from settlement to the next coupon is "period days minus days already accrued" (Excel's DSC = E - A,
QuantLib's stepwise discount time), never a direct day count from settlement. With a payment date rolled for
a holiday the same rule applies to every later step. (A direct count was a real bug: SUBMISSION.md section 8.)

**ACT/ACT ICMA with rolled payment dates (`payment` basis).** A date is placed by its position on the bond's
own schedule (period k ends at position k+1); a payment rolled past a period end is measured inside the next
actual period, not a notional period built by month arithmetic, which drifts after a clamped date
(29 Feb + 1 month = 29 Mar, but the next coupon is 30 Mar), found by an independent review.

**Differences from QuantLib that remain (each verified, none excluded blindly).**
* ICMA first-stub quasi-coupon date: we use the date the bond would have paid on, anchored on the maturity day
  (31 Dec); QuantLib's bond takes "first coupon minus one tenor" (30 Jun - 6m = 30 Dec), and with the EOM flag
  applies month-end from the first coupon. The parity test proves this is the only difference: QuantLib's own
  `ActualActual(ISMA)` formula, given our reference period, reproduces our accrued exactly.
* ICMA one-period bonds: QuantLib's schedule-based counter ignores the reference period its own coupon
  reports; QuantLib's plain ISMA formula with that period gives our number. These are the 20 of 10,000
  benchmark bonds that disagree.
* EOM flag on a business-day calendar: QuantLib treats the last BUSINESS day as month end (maturity Fri
  29 Apr 2016 with 30 Apr a Saturday rolls the schedule to 30 Oct 2015; we keep 29 Oct, the ISDA calendar rule).
* QuantLib's schedule-bound ISMA counter raises when an adjusted maturity falls past the unadjusted schedule
  end; such bonds are counted as "QuantLib cannot price" (204 of 10,204 generated in the benchmark).
* Ex-coupon settled exactly on the first day of a period whose payment is already ex: QuantLib returns 0
  accrued (its `d <= accrual start` check comes first), we return minus the full coupon so the clean price
  stays continuous.

## Record date and ex-coupon trading (opt-in: `record_date_days`)

SEBI requires listed non-convertible securities to fix the record date 15 days before the due date of
interest or principal (NSE circular dated 10 Sep 2024, file 1009202437, quoting the SEBI amendment). The holder on
the record date receives that payment. Set `record_date_days` on the term sheet to price this; it is off
by default, which keeps every other result unchanged.

For a settlement on or after `pay_date - record_date_days` (and before the pay date):

* that period's whole payment (coupon and any principal) is removed from the buyer's cash flows;
* accrued becomes negative, `-coupon x yf(settlement, period end)`, so the clean price is continuous
  across the record date (the gilt-market treatment);
* settling inside this window for the final payment raises a typed `ValidationError`: nothing is left to buy.

What is sourced and what is checked: the 15-day rule is from the circular. The pricing (removed payments,
negative accrued) agrees with QuantLib's own `exCouponPeriod` option to 1e-8 on random bonds of every
frequency, including monthly bonds where a long window makes two payments ex at once
(`test_ex_coupon_bonds_match_quantlib_ex_coupon_option`). That test found a real bug: only the current
period's payment was being checked. Remaining differences are the two documented above. I found no SEBI/NSE
text that prescribes the ex-period accrued amount; matching QuantLib is the evidence, not a regulation. The
vectorised compiler hands ex-coupon bonds to the scalar compiler.

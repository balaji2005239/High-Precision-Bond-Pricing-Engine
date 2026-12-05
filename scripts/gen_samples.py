"""Regenerate data/samples/*. Deterministic: same seed -> byte-identical files."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "src"))
from bondpx.datagen import gen_curve, gen_quotes, gen_termsheets  # noqa: E402

out = pathlib.Path(__file__).resolve().parents[1] / "data" / "samples"
ts = gen_termsheets(30, seed=7)
quotes = gen_quotes(ts, seed=8)

# Hand-written bonds so the one-command demo exercises the hard features, not only plain bullets
# (settlement 2026-12-07). Each id says what it shows.
FEATURES = [
    ({"id": "EOM-30360-MONTHEND", "issue_date": "2024-02-29", "maturity": "2031-08-31", "coupon_rate": 0.0675,
      "frequency": 2, "day_count": "THIRTY_360_US", "calendar": "WEEKENDS", "bdc": "MODIFIED_FOLLOWING", "eom": True},
     {"type": "clean_price", "value": 98.75}),
    ({"id": "AMORTISING-25PCT", "issue_date": "2024-03-15", "maturity": "2030-03-15", "coupon_rate": 0.0825,
      "frequency": 1, "day_count": "ACT_ACT_INDIA", "calendar": "WEEKENDS", "face": 1000000,
      "amortization": [{"date": "2026-03-15", "fraction": 0.25}, {"date": "2028-03-15", "fraction": 0.25}]},
     {"type": "yield", "value": 0.0790}),
    ({"id": "EX-COUPON-15D", "issue_date": "2025-06-15", "maturity": "2030-12-15", "coupon_rate": 0.0910,
      "frequency": 2, "day_count": "ACT_ACT_INDIA", "calendar": "IN", "record_date_days": 15},
     {"type": "dirty_price", "value": 101.40}),
    ({"id": "IN-CAL-XMAS-ROLL", "issue_date": "2025-12-25", "maturity": "2027-12-25", "coupon_rate": 0.0750,
      "frequency": 2, "day_count": "ACT_ACT_INDIA", "calendar": "IN", "bdc": "FOLLOWING"},
     {"type": "yield", "value": 0.0712}),
    ({"id": "SHORT-STUB-ICMA-MONTHLY", "issue_date": "2026-05-20", "maturity": "2033-09-30", "coupon_rate": 0.0600,
      "frequency": 12, "day_count": "ACT_ACT_ICMA", "calendar": "WEEKENDS", "bdc": "FOLLOWING"},
     {"type": "z_spread", "value": 0.0150}),
    ({"id": "LONG-FIRST-STUB", "issue_date": "2026-09-01", "maturity": "2036-11-15", "coupon_rate": 0.0700,
      "frequency": 2, "day_count": "ACT_365F", "calendar": "WEEKENDS", "stub": "LONG_FIRST"},
     {"type": "yield", "value": 0.0745}),
    ({"id": "MATURITY-PRECEDING", "issue_date": "2025-01-31", "maturity": "2028-10-31", "coupon_rate": 0.0880,
      "frequency": 4, "day_count": "ACT_360", "calendar": "WEEKENDS", "bdc": "FOLLOWING", "maturity_bdc": "PRECEDING"},
     {"type": "yield", "value": 0.0815}),
    # Deliberately invalid: shows that one bad row is rejected with a field-named error and the rest prices.
    ({"id": "BAD-MATURITY-BEFORE-ISSUE", "issue_date": "2027-01-01", "maturity": "2026-01-01", "coupon_rate": 0.05},
     {"type": "yield", "value": 0.05}),
]
for t, q in FEATURES:
    ts.append(t)
    quotes[t["id"]] = q
(out / "termsheets.json").write_text(json.dumps(ts, indent=2) + "\n")
(out / "quotes.json").write_text(json.dumps(quotes, indent=2) + "\n")
(out / "curve.json").write_text(json.dumps(gen_curve(), indent=2) + "\n")
# Synthetic RFQ sample (priced by the engine); `bondpx run` fits it when rfq.csv is present in the data folder.
from datetime import date  # noqa: E402

from bondpx.elasticity import engine_rfq  # noqa: E402
from bondpx.models import parse_termsheet  # noqa: E402

_demo = parse_termsheet({"id": "RFQ-DEMO", "issue_date": "2023-06-15", "maturity": "2033-06-15", "coupon_rate": 0.0725,
                         "frequency": 2, "day_count": "ACT_ACT_ICMA", "calendar": "WEEKENDS"})
_p, _q, _ = engine_rfq(_demo, date(2026, 12, 7), seed=2026, n=500, true_elasticity=-1.8)
(out / "rfq.csv").write_text("price,quantity\n" + "".join(f"{a!r},{b!r}\n" for a, b in zip(_p.tolist(), _q.tolist())))
print("wrote", out)

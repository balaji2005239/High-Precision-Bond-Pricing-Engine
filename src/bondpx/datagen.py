"""Seeded synthetic portfolio generator (term sheets, quotes, curve). Deterministic per seed."""
from __future__ import annotations

import random
from datetime import date, timedelta

DAY_COUNTS = ["ACT_ACT_ICMA", "ACT_ACT_ISDA", "THIRTY_360_US", "THIRTY_E_360", "ACT_360", "ACT_365F", "ACT_ACT_INDIA"]


def gen_termsheets(n: int, seed: int = 42, as_of: date = date(2026, 12, 4)) -> list[dict]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        tenor_y = rng.choice([1, 2, 3, 5, 7, 10, 15, 20, 30])
        age_days = rng.randint(0, 365 * min(tenor_y, 5) - 60) if tenor_y > 1 else rng.randint(0, 200)
        issue = as_of - timedelta(days=age_days)
        maturity = issue + timedelta(days=int(tenor_y * 365.25) + rng.randint(-20, 20))
        if maturity <= as_of + timedelta(days=30):
            maturity = as_of + timedelta(days=rng.randint(60, 3000))
        ts = {
            "id": f"BOND{i:05d}",
            "face": 100.0,
            "issue_date": issue.isoformat(),
            "maturity": maturity.isoformat(),
            "coupon_rate": round(rng.choice([0.0, 0.0, 0.0525, 0.065, 0.0725, 0.0825, 0.09, 0.105, 0.125]), 5),
            "frequency": rng.choice([1, 2, 2, 4, 12]),
            "day_count": rng.choice(DAY_COUNTS),
            "calendar": rng.choice(["WEEKENDS", "WEEKENDS", "NONE"]),
            "bdc": rng.choice(["FOLLOWING", "MODIFIED_FOLLOWING", "UNADJUSTED"]),
            "eom": False,
        }
        if ts["day_count"] == "ACT_ACT_INDIA":
            ts["frequency"] = rng.choice([1, 2, 4])
        out.append(ts)
    return out


def gen_quotes(termsheets: list[dict], seed: int = 43) -> dict[str, dict]:
    rng = random.Random(seed)
    return {t["id"]: {"type": "yield", "value": round(rng.uniform(0.045, 0.14), 5)} for t in termsheets}


def gen_curve() -> dict:
    return {
        "tenors": [0.25, 0.5, 1, 2, 3, 5, 7, 10, 20, 30],
        "rates": [0.0610, 0.0625, 0.0640, 0.0660, 0.0675, 0.0700, 0.0715, 0.0730, 0.0745, 0.0750],
    }

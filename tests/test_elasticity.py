from __future__ import annotations

import numpy as np
import pytest

from bondpx.elasticity import estimate_elasticity, synthetic_rfq
from bondpx.errors import ValidationError


@pytest.mark.parametrize("true_e", [-0.6, -1.0, -1.8, -3.5])
def test_recovers_known_elasticity_out_of_sample(true_e):
    # Fit on one seed, evaluate coverage across many OTHER seeds (no tuning on the test seeds).
    covered = 0
    for seed in range(1000, 1060):
        p, q = synthetic_rfq(seed, n=300, true_elasticity=true_e)
        fit = estimate_elasticity(p, q)
        covered += fit.ci95[0] <= true_e <= fit.ci95[1]
    assert covered / 60 >= 0.88  # nominal 95%; allow sampling noise on 60 replications


def test_point_estimate_close_and_exact_noiseless():
    p, q = synthetic_rfq(1, n=400, true_elasticity=-2.0, noise_sd=0.0)
    fit = estimate_elasticity(p, q)
    assert fit.elasticity == pytest.approx(-2.0, abs=1e-9)
    assert fit.r_squared == pytest.approx(1.0)
    assert fit.is_elastic


def test_revenue_prediction_matches_model():
    p, q = synthetic_rfq(2, n=400, true_elasticity=-2.0, noise_sd=0.0)
    fit = estimate_elasticity(p, q)
    assert fit.revenue_change_pct(-10) > 0  # elastic: cutting price raises revenue
    inelastic = estimate_elasticity(*synthetic_rfq(2, n=400, true_elasticity=-0.5, noise_sd=0.0))
    assert inelastic.revenue_change_pct(-10) < 0


def test_deterministic_given_seed():
    a, b = synthetic_rfq(7), synthetic_rfq(7)
    assert np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1])


@pytest.mark.parametrize("p,q", [
    ([1, 2], [1, 2]), ([1, 1, 1], [1, 2, 3]), ([1, -2, 3], [1, 2, 3]), ([1, 2, 3], [1, 0, 3]),
    ([1, 2, float("nan")], [1, 2, 3]), ([1, 2, 3], [1, 2]),
])
def test_bad_data_is_typed_error(p, q):
    with pytest.raises(ValidationError):
        estimate_elasticity(p, q)


def test_confidence_interval_has_honest_coverage():
    """Over many fresh samples the 95% CI must contain the true elasticity about 95% of the time."""
    hits = 0
    runs = 400
    for seed in range(5000, 5000 + runs):
        fit = estimate_elasticity(*synthetic_rfq(seed, n=200, true_elasticity=-1.8))
        hits += fit.ci95[0] <= -1.8 <= fit.ci95[1]
    assert 0.92 <= hits / runs <= 0.98


def test_low_r_squared_is_what_the_data_generating_process_allows():
    from bondpx.elasticity import expected_r_squared

    fit = estimate_elasticity(*synthetic_rfq(7, n=20000, true_elasticity=-1.8, price_sd=0.03, noise_sd=0.25))
    theory = expected_r_squared(-1.8, 0.03, 0.25)
    assert theory < 0.06 and abs(fit.r_squared - theory) < 0.01
    assert abs(fit.elasticity + 1.8) < 0.1  # tiny R^2 but a precisely estimated slope


def test_ci_width_shrinks_like_one_over_sqrt_n():
    w = []
    for n in (200, 800):
        f = estimate_elasticity(*synthetic_rfq(11, n=n))
        w.append(f.ci95[1] - f.ci95[0])
    assert 1.6 < w[0] / w[1] < 2.5  # 4x the data -> about half the width


def test_engine_linked_rfqs_recover_elasticity_through_engine_prices():
    from datetime import date

    from bondpx.elasticity import engine_rfq
    from bondpx.models import parse_termsheet

    ts = parse_termsheet({"id": "E", "issue_date": "2023-06-15", "maturity": "2033-06-15", "coupon_rate": 0.0725,
                          "frequency": 2, "day_count": "ACT_ACT_ICMA", "calendar": "WEEKENDS"})
    covered = 0
    for seed in range(40):
        p, q, lsd = engine_rfq(ts, date(2026, 12, 7), seed=seed, n=400, true_elasticity=-1.8)
        assert lsd > 0.01 and (p > 0).all() and len(set(p.round(8))) > 300  # prices really vary with yield
        fit = estimate_elasticity(p, q)
        covered += fit.ci95[0] <= -1.8 <= fit.ci95[1]
    assert covered >= 35  # ~95% of 40

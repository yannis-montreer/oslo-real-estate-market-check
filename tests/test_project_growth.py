# -*- coding: utf-8 -*-
"""Unit tests for scripts/project_growth.py."""
from __future__ import annotations

from datetime import date

import pytest

from scripts.project_growth import compute_growth_rate, format_projection, project_apartment


@pytest.fixture
def config():
    return {
        "on_plan": {
            "new_build_premium": 0.10,
            "off_plan_risk_discount": -0.04,
            "growth_rate_variance": 0.02,
        },
        "data": {
            "lookback_months_for_growth": 36,
            "precision_disclaimer": "Rough estimate, ±10-15%. Not a substitute for a professional valuation.",
            "min_reliable_growth_points": 3,
        },
    }


def _series(*points: tuple[str, float]) -> list[dict]:
    return [{"year_month": ym, "price_per_sqm_avg": price, "source": "test"} for ym, price in points]


# --------------------------------------------------------------------------
# full history - the price doubles over exactly 24 months, which gives an
# annualised rate of sqrt(2)-1, easy to check by hand.
# --------------------------------------------------------------------------

DOUBLING_24M = _series(
    ("2023-01", 100_000.0),
    ("2024-01", 141_421.36),  # intermediate point, consistent with steady growth
    ("2025-01", 200_000.0),
)


def test_compute_growth_rate_full_history():
    growth = compute_growth_rate(DOUBLING_24M, lookback_months=36, min_reliable_points=3)
    assert growth.warning is None
    assert growth.n_points == 3
    assert growth.span_months == 24
    expected_annual_rate = 2 ** 0.5 - 1  # ~41.42%/yr
    assert growth.annualized_rate == pytest.approx(expected_annual_rate, rel=1e-4)


def test_compute_growth_rate_respects_lookback_window():
    # a very old point (60 months) outside the lookback=36 window must be ignored
    series = _series(("2020-01", 1.0)) + DOUBLING_24M
    growth = compute_growth_rate(series, lookback_months=36, min_reliable_points=3)
    assert growth.n_points == 3  # the 2020 point is excluded
    assert growth.first_point["year_month"] == "2023-01"
    assert growth.annualized_rate == pytest.approx(2 ** 0.5 - 1, rel=1e-4)


# --------------------------------------------------------------------------
# insufficient history -> warning, no crash
# --------------------------------------------------------------------------

def test_compute_growth_rate_insufficient_history_single_point():
    growth = compute_growth_rate(_series(("2026-01", 100_000.0)), lookback_months=36, min_reliable_points=3)
    assert growth.annualized_rate is None
    assert growth.warning is not None
    assert "insufficient" in growth.warning.lower()


def test_compute_growth_rate_empty_series():
    growth = compute_growth_rate([], lookback_months=36, min_reliable_points=3)
    assert growth.annualized_rate is None
    assert growth.warning is not None


def test_project_apartment_insufficient_history_does_not_crash(config):
    bydel_data = {"Bjerke": _series(("2026-01", 80_000.0))}
    result = project_apartment(bydel="Bjerke", horizon_months=20, config=config, bydel_data=bydel_data)
    assert result.scenarios == []
    assert result.growth.warning is not None

    # format_projection must not raise, and must show the warning + the disclaimer
    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "insufficient" in text.lower()
    assert config["data"]["precision_disclaimer"] in text


def test_project_apartment_few_points_warns_but_still_computes(config):
    # only 2 points (< min_reliable_growth_points=3): still computed, but with
    # a reduced-reliability warning.
    bydel_data = {"Bjerke": DOUBLING_24M[:2]}
    result = project_apartment(bydel="Bjerke", horizon_months=20, config=config, bydel_data=bydel_data)
    assert result.scenarios  # computed anyway
    assert result.growth.warning is not None
    assert "limited" in result.growth.warning.lower()


# --------------------------------------------------------------------------
# low < central < high scenario, always
# --------------------------------------------------------------------------

@pytest.mark.parametrize("horizon_months", [1, 6, 20, 60])
def test_scenarios_are_monotonic(config, horizon_months):
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=horizon_months, config=config, bydel_data=bydel_data
    )
    low, central, high = result.scenarios
    assert low.label == "low" and central.label == "central" and high.label == "high"
    assert low.resale_price_per_sqm < central.resale_price_per_sqm < high.resale_price_per_sqm
    assert (
        low.fair_off_plan_price_per_sqm
        < central.fair_off_plan_price_per_sqm
        < high.fair_off_plan_price_per_sqm
    )
    assert low.annualized_rate < central.annualized_rate < high.annualized_rate


# --------------------------------------------------------------------------
# log-linear regression: robust to the noise of one extreme point
# --------------------------------------------------------------------------

def test_growth_rate_not_driven_by_a_single_noisy_endpoint():
    # Steady +3%/yr trend over 33 months, quarterly, with a first point
    # artificially 8% low (noisy quarter). A first/last-point rate would be
    # inflated by ~3 points; the regression must stay close to 3%.
    months = list(range(0, 34, 3))
    prices = [100_000 * 1.03 ** (m / 12) for m in months]
    prices[0] *= 0.92
    series = _series(*[(f"{2023 + (6 + m) // 12}-{(6 + m) % 12 + 1:02d}", p) for m, p in zip(months, prices)])

    growth = compute_growth_rate(series, lookback_months=36, min_reliable_points=3)
    endpoint_rate = (prices[-1] / prices[0]) ** (12 / 33) - 1

    assert endpoint_rate > 0.055  # the old method would have given ~6%
    assert abs(growth.annualized_rate - 0.03) < abs(endpoint_rate - 0.03) / 2
    assert growth.annualized_rate_stderr is not None and growth.annualized_rate_stderr > 0


def test_growth_rate_handles_irregular_spacing():
    # Exactly 10%/yr growth, irregularly spaced points (1, 7, 11 months apart).
    series = _series(
        ("2024-01", 100_000.0),
        ("2024-02", 100_000.0 * 1.1 ** (1 / 12)),
        ("2024-09", 100_000.0 * 1.1 ** (8 / 12)),
        ("2025-08", 100_000.0 * 1.1 ** (19 / 12)),
    )
    growth = compute_growth_rate(series, lookback_months=36, min_reliable_points=3)
    assert growth.annualized_rate == pytest.approx(0.10, rel=1e-6)
    assert growth.annualized_rate_stderr == pytest.approx(0.0, abs=1e-9)


def test_growth_rate_two_points_has_no_stderr():
    growth = compute_growth_rate(DOUBLING_24M[:2], lookback_months=36, min_reliable_points=3)
    assert growth.annualized_rate == pytest.approx(2 ** 0.5 - 1, rel=1e-4)
    assert growth.annualized_rate_stderr is None


# --------------------------------------------------------------------------
# horizon counted from today, not from the latest data point
# --------------------------------------------------------------------------

def test_horizon_counts_from_today_not_last_data_point(config):
    # Latest data 2025-01, today 2025-07 -> 6 months behind.
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=12, config=config, bydel_data=bydel_data,
        today=date(2025, 7, 15),
    )
    assert result.data_age_months == 6
    assert result.extrapolation_months == 18
    assert result.delivery_month == date(2026, 7, 1)

    central = next(s for s in result.scenarios if s.label == "central")
    expected_resale = 200_000.0 * (2 ** 0.5) ** (18 / 12)
    assert central.resale_price_per_sqm == pytest.approx(expected_resale, rel=1e-4)
    assert central.fair_off_plan_price_per_sqm == pytest.approx(
        expected_resale * 1.10 * 0.96, rel=1e-4
    )

    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "months from today" in text
    assert "~2026-07" in text
    assert "total extrapolation of 18 months" in text


def test_horizon_with_fresh_data_has_no_age_note(config):
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=12, config=config, bydel_data=bydel_data,
        today=date(2025, 1, 20),
    )
    assert result.data_age_months == 0
    assert result.extrapolation_months == 12
    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "total extrapolation" not in text


# --------------------------------------------------------------------------
# new-build premium: the data is resale, a fair off-plan price sits above it
# --------------------------------------------------------------------------

def test_fair_off_plan_price_applies_premium_and_risk_discount(config):
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=12, config=config, bydel_data=bydel_data,
        today=date(2025, 1, 1),
    )
    for s in result.scenarios:
        assert s.fair_off_plan_price_per_sqm == pytest.approx(s.resale_price_per_sqm * 1.10 * 0.96)
        assert s.fair_off_plan_price_per_sqm > s.resale_price_per_sqm  # net +5.6%

    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "resale" in text and "fair off-plan" in text
    assert "New-build premium: +10%" in text
    assert "net +5.6% over resale" in text


def test_legacy_discount_default_still_read_as_risk_discount(config):
    config["on_plan"] = {"discount_default": -0.05, "growth_rate_variance": 0.02}
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=12, config=config, bydel_data=bydel_data,
        today=date(2025, 1, 1),
    )
    assert result.new_build_premium == 0.0
    assert result.off_plan_risk_discount == -0.05
    s = result.scenarios[1]
    assert s.fair_off_plan_price_per_sqm == pytest.approx(s.resale_price_per_sqm * 0.95)


def test_project_apartment_rejects_non_positive_horizon(config):
    bydel_data = {"Bjerke": DOUBLING_24M}
    with pytest.raises(ValueError):
        project_apartment(bydel="Bjerke", horizon_months=0, config=config, bydel_data=bydel_data)

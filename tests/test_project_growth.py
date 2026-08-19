# -*- coding: utf-8 -*-
"""Tests unitaires pour scripts/project_growth.py."""
from __future__ import annotations

import pytest

from scripts.project_growth import compute_growth_rate, format_projection, project_apartment


@pytest.fixture
def config():
    return {
        "on_plan": {"discount_default": -0.04, "growth_rate_variance": 0.02},
        "data": {
            "lookback_months_for_growth": 36,
            "precision_disclaimer": "Estimation grossière, ±10-15%. Ne remplace pas une évaluation professionnelle.",
            "min_reliable_growth_points": 3,
        },
    }


def _series(*points: tuple[str, float]) -> list[dict]:
    return [{"year_month": ym, "price_per_sqm_median": price, "source": "test"} for ym, price in points]


# --------------------------------------------------------------------------
# historique complet (36 mois) - la doc du prix double sur 24 mois exacts
# donne un taux annualisé de sqrt(2)-1, facile à vérifier à la main.
# --------------------------------------------------------------------------

DOUBLING_24M = _series(
    ("2023-01", 100_000.0),
    ("2024-01", 141_421.36),  # point intermédiaire, cohérent avec une croissance régulière
    ("2025-01", 200_000.0),
)


def test_compute_growth_rate_full_history():
    growth = compute_growth_rate(DOUBLING_24M, lookback_months=36, min_reliable_points=3)
    assert growth.warning is None
    assert growth.n_points == 3
    assert growth.span_months == 24
    expected_annual_rate = 2 ** 0.5 - 1  # ~41.42%/an
    assert growth.annualized_rate == pytest.approx(expected_annual_rate, rel=1e-4)


def test_compute_growth_rate_respects_lookback_window():
    # un point très ancien (60 mois) hors fenêtre de lookback=36 doit être ignoré
    series = _series(("2020-01", 1.0)) + DOUBLING_24M
    growth = compute_growth_rate(series, lookback_months=36, min_reliable_points=3)
    assert growth.n_points == 3  # le point de 2020 est exclu
    assert growth.first_point["year_month"] == "2023-01"
    assert growth.annualized_rate == pytest.approx(2 ** 0.5 - 1, rel=1e-4)


# --------------------------------------------------------------------------
# historique insuffisant -> avertissement, pas de crash
# --------------------------------------------------------------------------

def test_compute_growth_rate_insufficient_history_single_point():
    growth = compute_growth_rate(_series(("2026-01", 100_000.0)), lookback_months=36, min_reliable_points=3)
    assert growth.annualized_rate is None
    assert growth.warning is not None
    assert "insuffisant" in growth.warning.lower()


def test_compute_growth_rate_empty_series():
    growth = compute_growth_rate([], lookback_months=36, min_reliable_points=3)
    assert growth.annualized_rate is None
    assert growth.warning is not None


def test_project_apartment_insufficient_history_does_not_crash(config):
    bydel_data = {"Bjerke": _series(("2026-01", 80_000.0))}
    result = project_apartment(bydel="Bjerke", horizon_months=20, config=config, bydel_data=bydel_data)
    assert result.scenarios == []
    assert result.growth.warning is not None

    # format_projection ne doit pas lever, et doit refléter l'avertissement + le disclaimer
    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "insuffisant" in text.lower()
    assert config["data"]["precision_disclaimer"] in text


def test_project_apartment_few_points_warns_but_still_computes(config):
    # 2 points seulement (< min_reliable_growth_points=3) : on calcule quand même,
    # mais avec un avertissement de fiabilité réduite.
    bydel_data = {"Bjerke": DOUBLING_24M[:2]}
    result = project_apartment(bydel="Bjerke", horizon_months=20, config=config, bydel_data=bydel_data)
    assert result.scenarios  # calcul quand même effectué
    assert result.growth.warning is not None
    assert "limité" in result.growth.warning.lower()


# --------------------------------------------------------------------------
# scénario bas < central < haut, systématiquement
# --------------------------------------------------------------------------

@pytest.mark.parametrize("horizon_months", [1, 6, 20, 60])
def test_scenarios_are_monotonic(config, horizon_months):
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=horizon_months, config=config, bydel_data=bydel_data
    )
    low, central, high = result.scenarios
    assert low.label == "bas" and central.label == "central" and high.label == "haut"
    assert low.price_per_sqm < central.price_per_sqm < high.price_per_sqm
    assert low.annualized_rate < central.annualized_rate < high.annualized_rate


def test_project_apartment_rejects_non_positive_horizon(config):
    bydel_data = {"Bjerke": DOUBLING_24M}
    with pytest.raises(ValueError):
        project_apartment(bydel="Bjerke", horizon_months=0, config=config, bydel_data=bydel_data)

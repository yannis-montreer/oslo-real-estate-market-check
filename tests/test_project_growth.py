# -*- coding: utf-8 -*-
"""Tests unitaires pour scripts/project_growth.py."""
from __future__ import annotations

from datetime import date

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
    return [{"year_month": ym, "price_per_sqm_avg": price, "source": "test"} for ym, price in points]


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


# --------------------------------------------------------------------------
# régression log-linéaire : robustesse au bruit d'un point extrême
# --------------------------------------------------------------------------

def test_growth_rate_not_driven_by_a_single_noisy_endpoint():
    # Tendance régulière à +3%/an sur 33 mois, trimestrielle, avec un premier
    # point artificiellement bas de 8% (trimestre bruité). Un taux premier/dernier
    # point serait gonflé de ~3 points ; la régression doit rester proche de 3%.
    months = list(range(0, 34, 3))
    prices = [100_000 * 1.03 ** (m / 12) for m in months]
    prices[0] *= 0.92
    series = _series(*[(f"{2023 + (6 + m) // 12}-{(6 + m) % 12 + 1:02d}", p) for m, p in zip(months, prices)])

    growth = compute_growth_rate(series, lookback_months=36, min_reliable_points=3)
    endpoint_rate = (prices[-1] / prices[0]) ** (12 / 33) - 1

    assert endpoint_rate > 0.055  # l'ancienne méthode aurait donné ~6%
    assert abs(growth.annualized_rate - 0.03) < abs(endpoint_rate - 0.03) / 2
    assert growth.annualized_rate_stderr is not None and growth.annualized_rate_stderr > 0


def test_growth_rate_handles_irregular_spacing():
    # Croissance exacte de 10%/an, points espacés irrégulièrement (1, 7, 11 mois).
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
# horizon compté à partir d'aujourd'hui, pas de la dernière donnée
# --------------------------------------------------------------------------

def test_horizon_counts_from_today_not_last_data_point(config):
    # Dernière donnée 2025-01, aujourd'hui 2025-07 -> 6 mois de retard.
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=12, config=config, bydel_data=bydel_data,
        today=date(2025, 7, 15),
    )
    assert result.data_age_months == 6
    assert result.extrapolation_months == 18
    assert result.delivery_month == date(2026, 7, 1)

    central = next(s for s in result.scenarios if s.label == "central")
    expected = 200_000.0 * (2 ** 0.5) ** (18 / 12) * (1 - 0.04)
    assert central.price_per_sqm == pytest.approx(expected, rel=1e-4)

    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "à partir d'aujourd'hui" in text
    assert "~2026-07" in text
    assert "extrapolation totale de 18 mois" in text


def test_horizon_with_fresh_data_has_no_age_note(config):
    bydel_data = {"Bjerke": DOUBLING_24M}
    result = project_apartment(
        bydel="Bjerke", horizon_months=12, config=config, bydel_data=bydel_data,
        today=date(2025, 1, 20),
    )
    assert result.data_age_months == 0
    assert result.extrapolation_months == 12
    text = format_projection(result, config["data"]["precision_disclaimer"])
    assert "extrapolation totale" not in text


def test_project_apartment_rejects_non_positive_horizon(config):
    bydel_data = {"Bjerke": DOUBLING_24M}
    with pytest.raises(ValueError):
        project_apartment(bydel="Bjerke", horizon_months=0, config=config, bydel_data=bydel_data)

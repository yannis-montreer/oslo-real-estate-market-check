# -*- coding: utf-8 -*-
"""Tests unitaires pour scripts/evaluate.py, + quelques tests d'intégration
CLI ciblant directement les critères d'acceptation du spec (bydel inconnu,
appel sans flags optionnels)."""
from __future__ import annotations

from datetime import date

import pytest

import cli
from scripts import data_access
from scripts.evaluate import (
    compute_adjustments,
    compute_size_adjustment,
    evaluate_apartment,
    format_evaluation,
)


@pytest.fixture
def config():
    return {
        "adjustments": {
            "elevator": 0.03,
            "balcony": 0.04,
            "ground_floor": -0.03,
            "top_floor_view": 0.05,
            "renovated_or_recent": 0.05,
            "old_no_renovation": -0.05,
            # égal au sqm utilisé dans la plupart des tests ci-dessous ->
            # ajustement de taille nul par défaut, pour ne pas devoir recalculer
            # toutes les assertions numériques existantes. Les tests dédiés à
            # compute_size_adjustment() plus bas utilisent d'autres tailles.
            "size_reference_sqm": 52,
            "size_elasticity": 0.20,
        },
        "on_plan": {"discount_default": -0.04, "growth_rate_variance": 0.02},
        "data": {
            "lookback_months_for_growth": 36,
            "precision_disclaimer": "Estimation grossière, ±10-15%. Ne remplace pas une évaluation professionnelle.",
            "verdict_neutral_band_pct": 3,
            "min_reliable_growth_points": 3,
            "reference_window_months": 9,
            "stale_data_warning_months": 6,
        },
        "bydels": [
            {"name": "Grünerløkka", "slug": "oslo-grunerlokka"},
            {"name": "Bjerke", "slug": "oslo-bjerke"},
        ],
    }


@pytest.fixture
def bydel_data():
    return {
        "Grünerløkka": [
            {"year_month": "2025-11", "price_per_sqm_avg": 88000.0, "source": "nordvikbolig"},
            {"year_month": "2026-01", "price_per_sqm_avg": 90000.0, "source": "nordvikbolig"},
        ],
    }


# --------------------------------------------------------------------------
# compute_adjustments
# --------------------------------------------------------------------------

def test_compute_adjustments_nominal(config):
    applied = compute_adjustments(
        config["adjustments"], elevator=True, balcony=True, floor=3, built_year=1998
    )
    labels = {a.label for a in applied}
    assert labels == {"ascenseur", "balcon"}
    assert sum(a.pct for a in applied) == pytest.approx(0.07)


def test_compute_adjustments_none_provided(config):
    assert compute_adjustments(config["adjustments"]) == []


def test_compute_adjustments_mutually_exclusive_age_rules(config):
    # construit après 2015 -> bonus, jamais le malus "ancien" en même temps
    applied = compute_adjustments(config["adjustments"], built_year=2020)
    assert [a.label for a in applied] == ["rénové/récent"]

    applied = compute_adjustments(config["adjustments"], built_year=1950)
    assert [a.label for a in applied] == ["ancien non rénové"]

    # entre les deux -> rien
    assert compute_adjustments(config["adjustments"], built_year=1998) == []


# --------------------------------------------------------------------------
# evaluate_apartment - cas nominal (tous les facteurs qualitatifs fournis)
# --------------------------------------------------------------------------

FRESH = date(2026, 2, 10)  # un mois après la dernière donnée du fixture -> pas d'avertissement "datée"


def test_evaluate_nominal_all_factors(config, bydel_data):
    # moyenne des 2 points de la fenêtre de 9 mois = (88000+90000)/2 = 89000.
    # ascenseur+balcon => ref = 89000*1.07 = 95230.
    result = evaluate_apartment(
        today=FRESH,
        price=85000 * 52,
        sqm=52,
        bydel="Grünerløkka",
        config=config,
        bydel_data=bydel_data,
        floor=3,
        elevator=True,
        balcony=True,
        built_year=1998,
    )
    assert result.reference_price == pytest.approx(89000.0)
    assert result.reference_period_start == "2025-11"
    assert result.reference_period_end == "2026-01"
    assert result.reference_n_points == 2
    assert result.adjusted_reference == pytest.approx(95230.0)
    assert result.price_per_sqm_input == pytest.approx(85000.0)
    assert result.raw_delta_pct == pytest.approx((85000 - 89000) / 89000 * 100)
    assert result.adjusted_delta_pct == pytest.approx((85000 - 95230) / 95230 * 100)
    assert result.verdict_label == "EN-DESSOUS DU"
    assert not result.warnings  # deux facteurs fournis -> pas d'avertissement "sans ajustement"

    text = format_evaluation(result, config["data"]["precision_disclaimer"])
    assert "ascenseur +3%" in text
    assert "balcon +4%" in text
    assert "EN-DESSOUS DU" in text
    assert "Prix/m² moyen du quartier" in text
    assert "moyenne de 2 points, 2025-11 → 2026-01" in text
    assert config["data"]["precision_disclaimer"] in text


# --------------------------------------------------------------------------
# evaluate_apartment - aucun facteur QUALITATIF fourni. L'ajustement de
# taille, lui, est toujours calculé (--sqm est obligatoire) : voir plus bas
# les tests dédiés à compute_size_adjustment(). Ici sqm=52=size_reference_sqm
# du fixture -> son effet est nul, donc adjusted_reference == reference_price
# quand même, par construction du fixture (pas par hasard du code).
# --------------------------------------------------------------------------

def test_evaluate_no_qualitative_factors_only_size_adjustment_applies(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        today=FRESH,
    )
    assert [a.label for a in result.applied_adjustments] == ["taille 52m²"]
    assert result.adjusted_reference == pytest.approx(result.reference_price)
    assert result.adjusted_delta_pct == pytest.approx(result.raw_delta_pct)
    assert any("Aucun flag qualitatif" in w for w in result.warnings)

    text = format_evaluation(result, config["data"]["precision_disclaimer"])
    # la ligne "Référence ajustée" est désormais toujours affichée puisque
    # l'ajustement de taille (même nul ici) fait partie de applied_adjustments
    assert "Référence ajustée" in text
    assert "taille 52m²" in text


# --------------------------------------------------------------------------
# compute_size_adjustment - courbe de taille
# --------------------------------------------------------------------------

def test_compute_size_adjustment_smaller_than_reference_is_positive(config):
    adj = compute_size_adjustment(config["adjustments"], sqm=26)  # moitié de la référence (52)
    assert adj is not None
    assert adj.pct > 0


def test_compute_size_adjustment_larger_than_reference_is_negative(config):
    adj = compute_size_adjustment(config["adjustments"], sqm=104)  # double de la référence
    assert adj is not None
    assert adj.pct < 0


def test_compute_size_adjustment_at_reference_is_zero(config):
    adj = compute_size_adjustment(config["adjustments"], sqm=52)
    assert adj.pct == pytest.approx(0.0)


def test_compute_size_adjustment_monotonic_decreasing_in_sqm(config):
    small = compute_size_adjustment(config["adjustments"], sqm=30)
    mid = compute_size_adjustment(config["adjustments"], sqm=60)
    large = compute_size_adjustment(config["adjustments"], sqm=100)
    assert small.pct > mid.pct > large.pct


def test_compute_size_adjustment_disabled_when_elasticity_zero(config):
    cfg = dict(config["adjustments"])
    cfg["size_elasticity"] = 0
    assert compute_size_adjustment(cfg, sqm=30) is None


def test_compute_size_adjustment_disabled_when_config_keys_missing():
    assert compute_size_adjustment({}, sqm=30) is None


# --------------------------------------------------------------------------
# bydel inexistant
# --------------------------------------------------------------------------

def test_resolve_unknown_bydel_lists_available(config):
    with pytest.raises(data_access.UnknownBydelError) as exc_info:
        data_access.resolve_bydel_name("Bydel Qui N'Existe Pas", config)
    message = str(exc_info.value)
    assert "Grünerløkka" in message
    assert "Bjerke" in message


def test_resolve_bydel_name_case_insensitive(config):
    assert data_access.resolve_bydel_name("bjerke", config) == "Bjerke"
    assert data_access.resolve_bydel_name("GRÜNERLØKKA", config) == "Grünerløkka"


# --------------------------------------------------------------------------
# prix très au-dessus / très en-dessous -> verdict cohérent
# --------------------------------------------------------------------------

def test_evaluate_way_above_market(config, bydel_data):
    result = evaluate_apartment(
        price=180000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "AU-DESSUS DU"
    assert result.adjusted_delta_pct > 50


def test_evaluate_way_below_market(config, bydel_data):
    result = evaluate_apartment(
        price=45000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "EN-DESSOUS DU"
    assert result.adjusted_delta_pct < -30


def test_evaluate_within_neutral_band_is_aligned(config, bydel_data):
    # ~2% au-dessus de la moyenne (89000), aucun ajustement -> dans la bande neutre (3%)
    result = evaluate_apartment(
        price=90900 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "ALIGNÉ SUR"


# --------------------------------------------------------------------------
# référence = moyenne des points récents, pas le seul dernier point
# --------------------------------------------------------------------------

def test_reference_averages_recent_quarters_and_ignores_older(config):
    data = {
        "Bjerke": [
            {"year_month": "2024-04", "price_per_sqm_avg": 50000.0, "source": "nordvikbolig"},  # hors fenêtre
            {"year_month": "2025-07", "price_per_sqm_avg": 80000.0, "source": "nordvikbolig"},
            {"year_month": "2025-10", "price_per_sqm_avg": 84000.0, "source": "nordvikbolig"},
            {"year_month": "2026-01", "price_per_sqm_avg": 88000.0, "source": "nordvikbolig"},
            {"year_month": "2026-04", "price_per_sqm_avg": 80000.0, "source": "nordvikbolig"},  # trimestre bruité
        ]
    }
    result = evaluate_apartment(
        price=80000 * 52, sqm=52, bydel="Bjerke", config=config, bydel_data=data,
        today=date(2026, 5, 1),
    )
    assert result.reference_n_points == 4
    assert result.reference_period_start == "2025-07"
    assert result.reference_price == pytest.approx(83000.0)


def test_reference_window_zero_uses_latest_point_only(config):
    config["data"]["reference_window_months"] = 0
    data = {
        "Bjerke": [
            {"year_month": "2025-10", "price_per_sqm_avg": 84000.0, "source": "nordvikbolig"},
            {"year_month": "2026-01", "price_per_sqm_avg": 88000.0, "source": "nordvikbolig"},
        ]
    }
    result = evaluate_apartment(
        price=88000 * 52, sqm=52, bydel="Bjerke", config=config, bydel_data=data, today=FRESH,
    )
    assert result.reference_n_points == 1
    assert result.reference_price == 88000.0
    assert "(données 2026-01)" in format_evaluation(result, "x")


# --------------------------------------------------------------------------
# avertissement données datées
# --------------------------------------------------------------------------

def test_stale_data_warning(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        floor=2, today=date(2026, 12, 6),
    )
    assert result.data_age_months == 11
    assert any("Données datées" in w and "11 mois" in w for w in result.warnings)


def test_no_stale_warning_for_recent_data(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        floor=2, today=FRESH,
    )
    assert not any("Données datées" in w for w in result.warnings)


# --------------------------------------------------------------------------
# chargement CSV : nouvelle colonne + ancienne colonne `price_per_sqm_median`
# --------------------------------------------------------------------------

@pytest.mark.parametrize("column", ["price_per_sqm_avg", "price_per_sqm_median"])
def test_load_bydel_prices_accepts_new_and_legacy_column(tmp_path, column):
    csv_path = tmp_path / "prices.csv"
    csv_path.write_text(
        f"bydel,year_month,{column},source\nBjerke,2026-01,85000,nordvikbolig\n", encoding="utf-8"
    )
    data = data_access.load_bydel_prices(csv_path)
    assert data["Bjerke"][0]["price_per_sqm_avg"] == 85000.0


# --------------------------------------------------------------------------
# Intégration CLI - critères d'acceptation
# --------------------------------------------------------------------------

def test_cli_evaluate_without_optional_flags(capsys):
    rc = cli.main(["evaluate", "--price", "4500000", "--sqm", "52", "--bydel", "Grünerløkka"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "Bydel: Grünerløkka" in captured.out
    assert "Estimation grossière" in captured.out


def test_cli_evaluate_unknown_bydel_clean_error_no_traceback(capsys):
    rc = cli.main(["evaluate", "--price", "1000000", "--sqm", "50", "--bydel", "Pas Un Bydel"])
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""  # rien sur stdout
    assert "Bydel inconnu" in captured.err
    assert "disponibles" in captured.err
    assert "Traceback" not in captured.err

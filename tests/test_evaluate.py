# -*- coding: utf-8 -*-
"""Tests unitaires pour scripts/evaluate.py, + quelques tests d'intégration
CLI ciblant directement les critères d'acceptation du spec (bydel inconnu,
appel sans flags optionnels)."""
from __future__ import annotations

import pytest

import cli
from scripts import data_access
from scripts.evaluate import compute_adjustments, evaluate_apartment, format_evaluation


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
        },
        "on_plan": {"discount_default": -0.04, "growth_rate_variance": 0.02},
        "data": {
            "lookback_months_for_growth": 36,
            "precision_disclaimer": "Estimation grossière, ±10-15%. Ne remplace pas une évaluation professionnelle.",
            "verdict_neutral_band_pct": 3,
            "min_reliable_growth_points": 3,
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
            {"year_month": "2025-11", "price_per_sqm_median": 88000.0, "source": "nordvikbolig"},
            {"year_month": "2026-01", "price_per_sqm_median": 90000.0, "source": "nordvikbolig"},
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

def test_evaluate_nominal_all_factors(config, bydel_data):
    # median le plus récent = 90000 (2026-01). ascenseur+balcon => ref = 90000*1.07 = 96300.
    result = evaluate_apartment(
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
    assert result.median_price == 90000.0
    assert result.median_period == "2026-01"
    assert result.adjusted_reference == pytest.approx(96300.0)
    assert result.price_per_sqm_input == pytest.approx(85000.0)
    assert result.raw_delta_pct == pytest.approx((85000 - 90000) / 90000 * 100)
    assert result.adjusted_delta_pct == pytest.approx((85000 - 96300) / 96300 * 100)
    assert result.verdict_label == "EN-DESSOUS DU"
    assert not result.warnings  # deux facteurs fournis -> pas d'avertissement "sans ajustement"

    text = format_evaluation(result, config["data"]["precision_disclaimer"])
    assert "ascenseur +3%" in text
    assert "balcon +4%" in text
    assert "EN-DESSOUS DU" in text
    assert config["data"]["precision_disclaimer"] in text


# --------------------------------------------------------------------------
# evaluate_apartment - aucun facteur fourni -> fallback comparaison brute
# --------------------------------------------------------------------------

def test_evaluate_no_factors_falls_back_to_raw_comparison(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.applied_adjustments == []
    assert result.adjusted_reference == result.median_price
    assert result.adjusted_delta_pct == pytest.approx(result.raw_delta_pct)
    assert any("sans ajustement qualitatif" in w for w in result.warnings)

    text = format_evaluation(result, config["data"]["precision_disclaimer"])
    assert "Référence ajustée" not in text  # pas de ligne d'ajustement si rien n'a été appliqué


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
    # 1% au-dessus du median, aucun ajustement -> dans la bande neutre (3%)
    result = evaluate_apartment(
        price=90900 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "ALIGNÉ SUR"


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

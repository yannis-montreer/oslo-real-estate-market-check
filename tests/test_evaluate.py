# -*- coding: utf-8 -*-
"""Unit tests for scripts/evaluate.py, + a few CLI integration tests that
target the spec's acceptance criteria directly (unknown bydel, call
without optional flags)."""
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
            "high_floor": 0.04,
            "top_floor_view": 0.05,
            "parking": 0.05,
            "new_build": 0.30,
            "renovated": 0.05,
            "old_no_renovation": -0.05,
            # equal to the sqm used in most tests below -> zero size adjustment
            # by default, so the numeric assertions don't all need
            # recomputing. The compute_size_adjustment() tests further down
            # use other sizes.
            "size_reference_sqm": 52,
            "size_elasticity": 0.20,
        },
        "on_plan": {
            "new_build_premium": 0.10,
            "off_plan_risk_discount": -0.04,
            "growth_rate_variance": 0.02,
        },
        "data": {
            "lookback_months_for_growth": 36,
            "precision_disclaimer": "Rough estimate, ±10-15%. Not a substitute for a professional valuation.",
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


FRESH = date(2026, 2, 10)  # one month after the fixture's latest data -> no "stale" warning


# --------------------------------------------------------------------------
# compute_adjustments
# --------------------------------------------------------------------------

def test_compute_adjustments_nominal(config):
    applied = compute_adjustments(
        config["adjustments"], elevator=True, balcony=True, floor=3, built_year=1998
    )
    labels = {a.label for a in applied}
    assert labels == {"elevator", "balcony"}
    assert sum(a.pct for a in applied) == pytest.approx(0.07)


def test_compute_adjustments_none_provided(config):
    assert compute_adjustments(config["adjustments"]) == []


def test_compute_adjustments_mutually_exclusive_age_rules(config):
    adj = config["adjustments"]
    # 2015 or later -> new-build premium, even if also flagged renovated
    applied = compute_adjustments(adj, built_year=2015, renovated=True)
    assert [(a.label, a.pct) for a in applied] == [("built 2015+", 0.30)]

    # renovated older building -> renovation bonus, never the "old" penalty
    applied = compute_adjustments(adj, built_year=1950, renovated=True)
    assert [(a.label, a.pct) for a in applied] == [("renovated", 0.05)]
    applied = compute_adjustments(adj, renovated=True)
    assert [a.label for a in applied] == ["renovated"]

    applied = compute_adjustments(adj, built_year=1950)
    assert [a.label for a in applied] == ["old, not renovated"]

    # in between -> nothing
    assert compute_adjustments(adj, built_year=1998) == []
    assert compute_adjustments(adj, built_year=2014) == []


def test_compute_adjustments_floors(config):
    adj = config["adjustments"]
    labels = lambda f: [a.label for a in compute_adjustments(adj, floor=f)]
    assert labels(0) == ["ground floor"]
    assert labels(-1) == ["ground floor"]          # basement counts as ground
    assert labels(1) == labels(3) == []
    assert labels(4) == labels(9) == ["high floor"]


def test_compute_adjustments_view_and_parking(config):
    applied = compute_adjustments(config["adjustments"], top_floor_view=True, parking=True)
    assert [(a.label, a.pct) for a in applied] == [("open view", 0.05), ("parking", 0.05)]
    assert compute_adjustments(config["adjustments"], parking=False) == []


def test_compute_adjustments_old_config_without_new_keys(config):
    adj = {k: v for k, v in config["adjustments"].items() if k not in ("high_floor", "parking")}
    assert compute_adjustments(adj, floor=6, parking=True) == []


# --------------------------------------------------------------------------
# evaluate_apartment - nominal case (all qualitative factors given)
# --------------------------------------------------------------------------

def test_evaluate_nominal_all_factors(config, bydel_data):
    # average of the 2 points in the 9-month window = (88000+90000)/2 = 89000.
    # elevator+balcony => ref = 89000*1.07 = 95230.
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
    assert result.verdict_label == "BELOW"
    assert not result.warnings  # two factors given -> no "no adjustment" warning

    text = format_evaluation(result, config["data"]["precision_disclaimer"])
    assert "elevator +3%" in text
    assert "balcony +4%" in text
    assert "BELOW" in text
    assert "Neighbourhood average price/m²" in text
    assert "average of 2 points, 2025-11 → 2026-01" in text
    assert config["data"]["precision_disclaimer"] in text


# --------------------------------------------------------------------------
# evaluate_apartment - no QUALITATIVE factor given. The size adjustment is
# always computed (--sqm is required): see the compute_size_adjustment()
# tests below. Here sqm=52=size_reference_sqm of the fixture -> its effect is
# zero, so adjusted_reference == reference_price anyway, by construction of
# the fixture (not by accident of the code).
# --------------------------------------------------------------------------

def test_evaluate_no_qualitative_factors_only_size_adjustment_applies(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        today=FRESH,
    )
    assert [a.label for a in result.applied_adjustments] == ["size 52m² vs typical 52m²"]
    assert result.adjusted_reference == pytest.approx(result.reference_price)
    assert result.adjusted_delta_pct == pytest.approx(result.raw_delta_pct)
    assert any("No qualitative flag" in w for w in result.warnings)

    text = format_evaluation(result, config["data"]["precision_disclaimer"])
    # the "Adjusted reference" line is now always shown since the size
    # adjustment (even zero here) is part of applied_adjustments
    assert "Adjusted reference" in text
    assert "size 52m² vs typical 52m²" in text


# --------------------------------------------------------------------------
# compute_size_adjustment - size curve
# --------------------------------------------------------------------------

def test_compute_size_adjustment_smaller_than_reference_is_positive(config):
    adj = compute_size_adjustment(config["adjustments"], sqm=26)  # half the reference (52)
    assert adj is not None
    assert adj.pct > 0


def test_compute_size_adjustment_larger_than_reference_is_negative(config):
    adj = compute_size_adjustment(config["adjustments"], sqm=104)  # twice the reference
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


def test_compute_size_adjustment_uses_bydel_reference_over_global(config):
    adj = compute_size_adjustment(config["adjustments"], sqm=52, reference_sqm=85)
    assert adj.pct == pytest.approx((85 / 52) ** 0.20 - 1)
    assert adj.label == "size 52m² vs typical 85m²"


def test_evaluate_uses_the_bydels_own_typical_size(config, bydel_data):
    # Same 52 m² flat: neutral in a bydel of 52 m² flats, a clear bonus in a
    # bydel where flats average 85 m².
    config["bydels"][0]["size_reference_sqm"] = 85
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        today=FRESH,
    )
    size_adj = result.applied_adjustments[0]
    assert size_adj.label == "size 52m² vs typical 85m²"
    assert size_adj.pct == pytest.approx((85 / 52) ** 0.20 - 1)
    assert result.adjusted_reference == pytest.approx(89000 * (85 / 52) ** 0.20)


def test_evaluate_falls_back_to_global_size_reference(config, bydel_data):
    # no size_reference_sqm on the bydel entry -> adjustments.size_reference_sqm (52)
    result = evaluate_apartment(
        price=90000 * 40, sqm=40, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        today=FRESH,
    )
    assert result.applied_adjustments[0].label == "size 40m² vs typical 52m²"


# --------------------------------------------------------------------------
# unknown bydel
# --------------------------------------------------------------------------

def test_resolve_unknown_bydel_lists_available(config):
    with pytest.raises(data_access.UnknownBydelError) as exc_info:
        data_access.resolve_bydel_name("Bydel That Does Not Exist", config)
    message = str(exc_info.value)
    assert "Grünerløkka" in message
    assert "Bjerke" in message


def test_resolve_bydel_name_case_insensitive(config):
    assert data_access.resolve_bydel_name("bjerke", config) == "Bjerke"
    assert data_access.resolve_bydel_name("GRÜNERLØKKA", config) == "Grünerløkka"


# --------------------------------------------------------------------------
# price far above / far below -> consistent verdict
# --------------------------------------------------------------------------

def test_evaluate_way_above_market(config, bydel_data):
    result = evaluate_apartment(
        price=180000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "ABOVE"
    assert result.adjusted_delta_pct > 50


def test_evaluate_way_below_market(config, bydel_data):
    result = evaluate_apartment(
        price=45000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "BELOW"
    assert result.adjusted_delta_pct < -30


def test_evaluate_within_neutral_band_is_aligned(config, bydel_data):
    # ~2% above the average (89000), no adjustment -> inside the neutral band (3%)
    result = evaluate_apartment(
        price=90900 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data
    )
    assert result.verdict_label == "IN LINE WITH"


# --------------------------------------------------------------------------
# reference = average of recent points, not only the latest point
# --------------------------------------------------------------------------

def test_reference_averages_recent_quarters_and_ignores_older(config):
    data = {
        "Bjerke": [
            {"year_month": "2024-04", "price_per_sqm_avg": 50000.0, "source": "nordvikbolig"},  # outside window
            {"year_month": "2025-07", "price_per_sqm_avg": 80000.0, "source": "nordvikbolig"},
            {"year_month": "2025-10", "price_per_sqm_avg": 84000.0, "source": "nordvikbolig"},
            {"year_month": "2026-01", "price_per_sqm_avg": 88000.0, "source": "nordvikbolig"},
            {"year_month": "2026-04", "price_per_sqm_avg": 80000.0, "source": "nordvikbolig"},  # noisy quarter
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
    assert "(data 2026-01)" in format_evaluation(result, "x")


# --------------------------------------------------------------------------
# stale data warning
# --------------------------------------------------------------------------

def test_stale_data_warning(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        floor=2, today=date(2026, 12, 6),
    )
    assert result.data_age_months == 11
    assert any("Stale data" in w and "11 months" in w for w in result.warnings)


def test_no_stale_warning_for_recent_data(config, bydel_data):
    result = evaluate_apartment(
        price=90000 * 52, sqm=52, bydel="Grünerløkka", config=config, bydel_data=bydel_data,
        floor=2, today=FRESH,
    )
    assert not any("Stale data" in w for w in result.warnings)


# --------------------------------------------------------------------------
# CSV loading: new column + legacy `price_per_sqm_median` column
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
# CLI integration - acceptance criteria
# --------------------------------------------------------------------------

def test_cli_evaluate_without_optional_flags(capsys):
    rc = cli.main(["evaluate", "--price", "4500000", "--sqm", "52", "--bydel", "Grünerløkka"])
    captured = capsys.readouterr()
    assert rc == 0
    assert "Bydel: Grünerløkka" in captured.out
    assert "Rough estimate" in captured.out


def test_cli_evaluate_unknown_bydel_clean_error_no_traceback(capsys):
    rc = cli.main(["evaluate", "--price", "1000000", "--sqm", "50", "--bydel", "Not A Bydel"])
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""  # nothing on stdout
    assert "Unknown bydel" in captured.err
    assert "Available" in captured.err
    assert "Traceback" not in captured.err


def test_compute_adjustments_centred_on_shares(config):
    adj = {**config["adjustments"], "shares": {"balcony": 0.75, "new_build": 0.20}}
    # has it -> effect x (1 - share); lacks it -> -effect x share; unknown -> nothing
    [a] = compute_adjustments(adj, balcony=True)
    assert (a.label, a.pct) == ("balcony", pytest.approx(0.04 * 0.25))
    [a] = compute_adjustments(adj, balcony=False)
    assert (a.label, a.pct) == ("no balcony", pytest.approx(-0.04 * 0.75))
    assert compute_adjustments(adj, balcony=None) == []
    # keys without a share keep the old behaviour
    assert compute_adjustments(adj, elevator=False) == []
    [a] = compute_adjustments(adj, elevator=True)
    assert a.pct == pytest.approx(0.03)
    # building age
    [a] = compute_adjustments(adj, built_year=2020)
    assert (a.label, a.pct) == ("built 2015+", pytest.approx(0.30 * 0.80))
    [a] = compute_adjustments(adj, built_year=1998)
    assert (a.label, a.pct) == ("built before 2015", pytest.approx(-0.30 * 0.20))
    labels = [a.label for a in compute_adjustments(adj, built_year=1950, renovated=True)]
    assert labels == ["built before 2015", "renovated"]
    labels = [a.label for a in compute_adjustments(adj, built_year=1950)]
    assert labels == ["built before 2015", "old, not renovated"]

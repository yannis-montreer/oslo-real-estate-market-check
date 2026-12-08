# -*- coding: utf-8 -*-
"""
Scoring logic for a given apartment (spec, "Business logic — Part 1").

Calculation and display are deliberately separate: `evaluate_apartment()`
only computes on already-loaded data and returns a structure; text
formatting lives in `format_evaluation()`. This keeps the calculations
testable without depending on the real CSV or on console output (see
tests/test_evaluate.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from scripts.data_access import get_price_series, months_between, parse_year_month

# Deviation (in %) below which the price is considered "in line with" the
# market rather than clearly above/below. See config.yaml: data.verdict_neutral_band_pct.
DEFAULT_NEUTRAL_BAND_PCT = 3.0

# Window (in months, counted back from the latest point) over which points are
# averaged to get the neighbourhood reference. See config.yaml:
# data.reference_window_months.
DEFAULT_REFERENCE_WINDOW_MONTHS = 9

# Beyond this age (months between the latest data point and today), warn that
# the reference is out of date. See config.yaml: data.stale_data_warning_months.
DEFAULT_STALE_DATA_WARNING_MONTHS = 6


@dataclass
class AppliedAdjustment:
    label: str
    pct: float  # fraction, e.g. 0.03 for +3%


@dataclass
class EvaluationResult:
    bydel: str
    reference_price: float          # average of the points in the reference window
    reference_period_start: str     # YYYY-MM of the oldest averaged point
    reference_period_end: str       # YYYY-MM of the most recent averaged point
    reference_n_points: int
    reference_source: str
    price_per_sqm_input: float
    applied_adjustments: list[AppliedAdjustment]
    adjusted_reference: float
    raw_delta_pct: float
    adjusted_delta_pct: float
    verdict_label: str
    is_fallback_source: bool
    neutral_band_pct: float = DEFAULT_NEUTRAL_BAND_PCT
    data_age_months: int = 0
    warnings: list[str] = field(default_factory=list)


def compute_adjustments(
    adjustments_cfg: dict[str, Any],
    *,
    elevator: bool | None = None,
    balcony: bool | None = None,
    floor: int | None = None,
    top_floor_view: bool | None = None,
    built_year: int | None = None,
    renovated: bool | None = None,
    parking: bool | None = None,
) -> list[AppliedAdjustment]:
    """Turn the qualitative flags into a list of applicable adjustments.

    Each factor from the spec becomes a condition here. Optional flags
    (`top_floor_view`, `renovated`, `parking`) are added to the four named in
    the spec (`--floor`, `--elevator`, `--balcony`, `--built-year`). See
    README, "Deviations from the spec". Most values in config.yaml are
    measured from FINN data by scripts/calibrate_finn.py.

    Floors count from 0 (ground floor = 0, i.e. Norwegian "1. etasje").

    Centring: the bydel average price already includes the usual mix of
    features (most Oslo flats have a balcony, about one in five is a new
    build). So a measured effect E for a feature that a share S of flats
    have is applied as E·(1-S) when the flat has it and -E·S when it does
    not; an unknown flag (None) changes nothing. The shares live in
    `adjustments.shares`; a feature without a share is applied the old way
    (E when present, nothing when absent).
    """
    shares = adjustments_cfg.get("shares") or {}
    applied: list[AppliedAdjustment] = []

    def rule(key: str, present: bool | None, label_yes: str, label_no: str) -> None:
        if present is None or key not in adjustments_cfg:
            return
        effect, share = adjustments_cfg[key], shares.get(key, 0.0)
        pct = effect * (1 - share) if present else -effect * share
        if pct:
            applied.append(AppliedAdjustment(label_yes if present else label_no, pct))

    rule("elevator", elevator, "elevator", "no elevator")
    rule("balcony", balcony, "balcony", "no balcony")
    rule("ground_floor", None if floor is None else floor <= 0, "ground floor", "not ground floor")
    # Measured on FINN's floor 5+ (counted from 1), i.e. floor 4+ here.
    rule("high_floor", None if floor is None else floor >= 4, "high floor", "not high floor")
    rule("top_floor_view", top_floor_view, "open view", "no view")
    rule("parking", parking, "parking", "no parking")

    # Building age / condition. A building from 2015 or later gets the
    # (measured) new-build premium, any older known year its centred
    # counterpart. Renovation and "old, not renovated" are heuristics without
    # a share, and only apply to buildings before 2015.
    new_build = None if built_year is None else built_year >= 2015
    rule("new_build", new_build, "built 2015+", "built before 2015")
    if not new_build:
        if renovated:
            rule("renovated", True, "renovated", "")
        elif built_year is not None and built_year < 1960:
            rule("old_no_renovation", True, "old, not renovated", "")

    return applied


def compute_size_adjustment(
    adjustments_cfg: dict[str, Any], sqm: float, reference_sqm: float | None = None
) -> AppliedAdjustment | None:
    """Size effect: small units sell for more per m² than large ones, almost
    everywhere. Unlike the qualitative adjustments, this one needs no
    dedicated CLI flag: --sqm is already required, so it is always computed
    (see README, "Deviations from the spec").

    A smooth curve rather than steps, to avoid an artificial threshold
    between e.g. 49 m² and 51 m²:

        adjustment = (size_reference_sqm / sqm) ** size_elasticity - 1

    `size_reference_sqm` is the "neutral" size (zero adjustment), and
    `size_elasticity` controls the strength of the effect.

    The neutral size should be the typical size of the homes behind the
    price reference: a bydel's average price/m² already reflects its own mix
    of unit sizes (Sagene sells ~55 m² flats, Vestre Aker ~85 m²). So the
    caller passes `reference_sqm`, the bydel's own typical size from
    config.yaml (`bydels[].size_reference_sqm`); the global
    `adjustments.size_reference_sqm` is only the fallback.

    The elasticity is a heuristic starting value, NOT statistically calibrated on our data — we
    have no size information in data/bydel_prices.csv, only an average
    price/m² per bydel. SSB publishes a real empirical log(area) coefficient
    (table 14737, "Modell for beregning av boligverdi") broken down by
    grunnkrets/type/age, but using it properly would require a
    grunnkrets→bydel mapping table and a careful reading of their log-linear
    model — more rigour than this "rough" V1 aims for. Documented as a lead
    for a more thorough V2.

    Returns None if the config keys are missing or the elasticity is zero
    (a way to disable the adjustment without touching the code: set
    `size_elasticity: 0` in config.yaml).
    """
    reference = reference_sqm or adjustments_cfg.get("size_reference_sqm")
    elasticity = adjustments_cfg.get("size_elasticity")
    if not reference or not elasticity or sqm <= 0:
        return None
    pct = (reference / sqm) ** elasticity - 1
    return AppliedAdjustment(f"size {sqm:.0f}m² vs typical {reference:.0f}m²", pct)


def bydel_size_reference(config: dict[str, Any], bydel: str) -> float | None:
    """Typical apartment size for `bydel` from config.yaml, or None."""
    for entry in config.get("bydels", []):
        if entry.get("name") == bydel:
            return entry.get("size_reference_sqm")
    return None


def compute_reference_price(
    series: list[dict[str, Any]], window_months: int
) -> tuple[float, list[dict[str, Any]]]:
    """Average of the points that are `window_months` months or less before
    the latest point. A single bydel quarter often moves ±5% from one point
    to the next: averaging the last 3-4 quarters steadies the verdict. The
    window is time-based (not a row count) so it behaves consistently for
    quarterly series (bydels) and monthly ones (the Sentrum fallback).
    Returns (average_price, points_used)."""
    pts = sorted(series, key=lambda p: p["year_month"])
    last_date = parse_year_month(pts[-1]["year_month"])
    window = [
        p for p in pts
        if months_between(parse_year_month(p["year_month"]), last_date) <= max(window_months, 0)
    ]
    return sum(p["price_per_sqm_avg"] for p in window) / len(window), window


def _verdict_label(delta_pct: float, neutral_band_pct: float) -> str:
    if abs(delta_pct) <= neutral_band_pct:
        return "IN LINE WITH"
    return "ABOVE" if delta_pct > 0 else "BELOW"


def evaluate_apartment(
    *,
    price: float,
    sqm: float,
    bydel: str,
    config: dict[str, Any],
    bydel_data: dict[str, list[dict[str, Any]]],
    floor: int | None = None,
    elevator: bool | None = None,
    balcony: bool | None = None,
    built_year: int | None = None,
    top_floor_view: bool | None = None,
    renovated: bool | None = None,
    parking: bool | None = None,
    extra_adjustments: list[AppliedAdjustment] | None = None,
    today: date | None = None,
) -> EvaluationResult:
    if sqm <= 0:
        raise ValueError("The floor area (--sqm) must be strictly positive.")
    if price <= 0:
        raise ValueError("The price (--price) must be strictly positive.")

    data_cfg = config.get("data", {})
    series = get_price_series(bydel_data, bydel)
    window_months = data_cfg.get("reference_window_months", DEFAULT_REFERENCE_WINDOW_MONTHS)
    reference_price, window = compute_reference_price(series, window_months)
    latest = window[-1]
    reference_source = latest["source"]

    today = today or date.today()
    data_age_months = max(
        0, months_between(parse_year_month(latest["year_month"]), date(today.year, today.month, 1))
    )

    price_per_sqm_input = price / sqm
    raw_delta_pct = (price_per_sqm_input - reference_price) / reference_price * 100

    qualitative = compute_adjustments(
        config["adjustments"],
        elevator=elevator,
        balcony=balcony,
        floor=floor,
        top_floor_view=top_floor_view,
        built_year=built_year,
        renovated=renovated,
        parking=parking,
    )
    size_adjustment = compute_size_adjustment(
        config["adjustments"], sqm, bydel_size_reference(config, bydel)
    )
    applied = ([size_adjustment] if size_adjustment is not None else []) + qualitative
    applied += list(extra_adjustments or [])
    total_adjustment_pct = sum(a.pct for a in applied)
    adjusted_reference = reference_price * (1 + total_adjustment_pct)
    adjusted_delta_pct = (price_per_sqm_input - adjusted_reference) / adjusted_reference * 100

    neutral_band = data_cfg.get("verdict_neutral_band_pct", DEFAULT_NEUTRAL_BAND_PCT)
    verdict = _verdict_label(adjusted_delta_pct, neutral_band)

    warnings: list[str] = []
    is_fallback = "fallback" in reference_source
    if is_fallback:
        warnings.append(
            f"'{bydel}' is not broken out individually by the data source. "
            f"The Oslo-wide average is used as a proxy (see README, \"Model limitations\")."
        )
    stale_after = data_cfg.get("stale_data_warning_months", DEFAULT_STALE_DATA_WARNING_MONTHS)
    if data_age_months > stale_after:
        warnings.append(
            f"Stale data: the most recent point ({latest['year_month']}) is "
            f"{data_age_months} months old. The market may have moved since — run "
            f"scripts/fetch_data.py if newer data has been published."
        )
    if not qualitative:
        warnings.append(
            "No qualitative flag given (--floor/--elevator/--balcony/--built-year/"
            "--view/--renovated/--parking): only the neighbourhood price/m² and the "
            "automatic size adjustment go into the reference below."
        )

    return EvaluationResult(
        bydel=bydel,
        reference_price=reference_price,
        reference_period_start=window[0]["year_month"],
        reference_period_end=latest["year_month"],
        reference_n_points=len(window),
        reference_source=reference_source,
        price_per_sqm_input=price_per_sqm_input,
        applied_adjustments=applied,
        adjusted_reference=adjusted_reference,
        raw_delta_pct=raw_delta_pct,
        adjusted_delta_pct=adjusted_delta_pct,
        verdict_label=verdict,
        is_fallback_source=is_fallback,
        neutral_band_pct=neutral_band,
        data_age_months=data_age_months,
        warnings=warnings,
    )


def _fmt_nok(value: float) -> str:
    return f"{round(value):,}".replace(",", " ") + " NOK"


def format_evaluation(result: EvaluationResult, precision_disclaimer: str) -> str:
    if result.reference_n_points > 1:
        period = (
            f"average of {result.reference_n_points} points, "
            f"{result.reference_period_start} → {result.reference_period_end}"
        )
    else:
        period = f"data {result.reference_period_end}"
    lines = [
        f"Bydel: {result.bydel}",
        f"Neighbourhood average price/m²: {_fmt_nok(result.reference_price)} ({period})",
        f"Apartment price/m²: {_fmt_nok(result.price_per_sqm_input)}",
    ]

    has_adjustments = bool(result.applied_adjustments)
    if has_adjustments:
        detail = ", ".join(f"{a.label} {a.pct * 100:+.0f}%" for a in result.applied_adjustments)
        lines.append(f"Adjusted reference ({detail}): {_fmt_nok(result.adjusted_reference)}")
        lines.append("")
        lines.append(
            f"Verdict: {result.verdict_label} the adjusted market, by about {result.adjusted_delta_pct:+.0f}%"
        )
        lines.append(f"(raw comparison with the neighbourhood alone: {result.raw_delta_pct:+.0f}%)")
    else:
        lines.append("")
        lines.append(
            f"Verdict: {result.verdict_label} the neighbourhood market, by about {result.raw_delta_pct:+.0f}%"
        )

    for w in result.warnings:
        lines.append(f"⚠ {w}")

    lines.append(f"⚠ {precision_disclaimer}")
    return "\n".join(lines)

# -*- coding: utf-8 -*-
"""
Projection for an off-plan purchase (spec, "Business logic — Part 2").

Trend method: log-linear regression (least squares of log(price) against
time in months) over ALL points in the lookback window, annualised:
rate = exp(12 × slope) - 1.

Why not a simple compound rate between the first and last point (the
previous version): bydel series are quarterly and noisy (±5% from one
quarter to the next). A rate computed from only two points depends heavily
on which quarter is used as the start: shifting the window by a single
quarter moved the rate by 1 to 2.5 points depending on the bydel, as much
as the width of the low/high scenarios. The regression uses every point and
stays correct with irregular spacing, since the x-axis is the actual number
of elapsed months (not a row index). No numpy: the closed-form formula fits
in a few lines and can be checked by hand.

The projection starts from the fitted trend value at the date of the latest
point (not the raw latest point, which would bring back the noise of the
last quarter), and the horizon is counted from TODAY: the months elapsed
between the latest data point and today are added to the extrapolation.

New-build vs resale: every price series used here (Nordvikbolig, SSB 07221)
covers RESALE homes. New builds usually sell at a premium per m² over
comparable resale homes, so the projected resale price is NOT what a fair
off-plan price looks like. Each scenario therefore shows two figures:

    resale          = trend value × (1 + growth) ** (months / 12)
    fair off-plan   = resale × (1 + new_build_premium) × (1 + off_plan_risk_discount)

The risk discount is what a buyer should ask for waiting until delivery
without being able to inspect the finished home. Both rates live in
config.yaml (`on_plan`) and are heuristics, not calibrated values.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

from scripts.data_access import add_months, get_price_series, months_between, parse_year_month


@dataclass
class GrowthResult:
    annualized_rate: float | None  # None if it cannot be computed
    n_points: int
    span_months: int
    first_point: dict[str, Any] | None
    last_point: dict[str, Any] | None
    warning: str | None
    # Value of the trend line at the date of the latest point (projection base).
    fitted_last_price: float | None = None
    # Standard error of the annualised rate (as a fraction), None if < 3 points.
    annualized_rate_stderr: float | None = None


@dataclass
class ProjectionScenario:
    label: str
    annualized_rate: float
    resale_price_per_sqm: float        # projected resale market at delivery
    fair_off_plan_price_per_sqm: float  # resale × new-build premium × off-plan risk discount


@dataclass
class ProjectionResult:
    bydel: str
    growth: GrowthResult
    horizon_months: int
    new_build_premium: float
    off_plan_risk_discount: float
    scenarios: list[ProjectionScenario]
    today: date | None = None
    data_age_months: int = 0
    extrapolation_months: int = 0
    delivery_month: date | None = None


def compute_growth_rate(
    series: list[dict[str, Any]],
    lookback_months: int,
    min_reliable_points: int,
) -> GrowthResult:
    pts = sorted(series, key=lambda p: p["year_month"])
    if not pts:
        return GrowthResult(None, 0, 0, None, None, "No data available for this bydel.")

    last_date = parse_year_month(pts[-1]["year_month"])
    windowed = [
        p for p in pts if months_between(parse_year_month(p["year_month"]), last_date) <= lookback_months
    ]

    n = len(windowed)
    if n < 2:
        return GrowthResult(
            None, n, 0, windowed[0] if windowed else None, windowed[-1] if windowed else None,
            f"Insufficient history ({n} point(s) over the last {lookback_months} months): "
            f"cannot compute a trend. Add more history to data/bydel_prices.csv "
            f"or run scripts/fetch_data.py again.",
        )

    first, last = windowed[0], windowed[-1]
    first_date = parse_year_month(first["year_month"])
    span_months = months_between(first_date, parse_year_month(last["year_month"]))

    if span_months <= 0:
        return GrowthResult(
            None, n, 0, first, last,
            "All available points share the same period: cannot compute a trend.",
        )

    xs = [months_between(first_date, parse_year_month(p["year_month"])) for p in windowed]
    ys = [math.log(p["price_per_sqm_avg"]) for p in windowed]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    sxx = sum((x - mean_x) ** 2 for x in xs)
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / sxx
    intercept = mean_y - slope * mean_x

    annualized_rate = math.exp(12 * slope) - 1
    fitted_last_price = math.exp(intercept + slope * xs[-1])

    stderr = None
    if n >= 3:
        residual_ss = sum((y - (intercept + slope * x)) ** 2 for x, y in zip(xs, ys))
        slope_se = math.sqrt(residual_ss / (n - 2) / sxx)
        # first-order propagation: d(exp(12s))/ds = 12·exp(12s)
        stderr = 12 * math.exp(12 * slope) * slope_se

    warning = None
    if n < min_reliable_points:
        warning = (
            f"Limited history ({n} points over {span_months} months): interpret the trend "
            f"with caution, the error on a rate computed from so few points is large."
        )

    return GrowthResult(
        annualized_rate, n, span_months, first, last, warning,
        fitted_last_price=fitted_last_price, annualized_rate_stderr=stderr,
    )


def project_apartment(
    *,
    bydel: str,
    horizon_months: int,
    config: dict[str, Any],
    bydel_data: dict[str, list[dict[str, Any]]],
    today: date | None = None,
) -> ProjectionResult:
    """`horizon_months` is counted from `today` (today by default), not from
    the latest available data point."""
    if horizon_months <= 0:
        raise ValueError("--horizon-months must be strictly positive.")

    today = today or date.today()
    current_month = date(today.year, today.month, 1)

    series = get_price_series(bydel_data, bydel)
    data_cfg = config["data"]
    on_plan_cfg = config["on_plan"]

    growth = compute_growth_rate(
        series,
        lookback_months=data_cfg["lookback_months_for_growth"],
        min_reliable_points=data_cfg.get("min_reliable_growth_points", 3),
    )

    data_age_months = 0
    if growth.last_point is not None:
        data_age_months = max(
            0, months_between(parse_year_month(growth.last_point["year_month"]), current_month)
        )
    extrapolation_months = data_age_months + horizon_months

    new_build_premium = on_plan_cfg.get("new_build_premium", 0.0)
    # `discount_default` is the former name of the off-plan risk discount;
    # still read so an older config.yaml keeps working.
    off_plan_risk_discount = on_plan_cfg.get(
        "off_plan_risk_discount", on_plan_cfg.get("discount_default", 0.0)
    )

    scenarios: list[ProjectionScenario] = []
    if growth.annualized_rate is not None and growth.fitted_last_price is not None:
        variance = on_plan_cfg["growth_rate_variance"]
        base_price = growth.fitted_last_price
        new_build_factor = (1 + new_build_premium) * (1 + off_plan_risk_discount)

        def extrapolate(annual_rate: float) -> float:
            if annual_rate <= -1:
                raise ValueError(
                    f"Annualised growth rate ({annual_rate:.1%}) implies a total market "
                    f"collapse: projection not reliable."
                )
            return base_price * (1 + annual_rate) ** (extrapolation_months / 12)

        for label, rate in (
            ("low", growth.annualized_rate - variance),
            ("central", growth.annualized_rate),
            ("high", growth.annualized_rate + variance),
        ):
            resale = extrapolate(rate)
            scenarios.append(ProjectionScenario(label, rate, resale, resale * new_build_factor))

    return ProjectionResult(
        bydel=bydel,
        growth=growth,
        horizon_months=horizon_months,
        new_build_premium=new_build_premium,
        off_plan_risk_discount=off_plan_risk_discount,
        scenarios=scenarios,
        today=current_month,
        data_age_months=data_age_months,
        extrapolation_months=extrapolation_months,
        delivery_month=add_months(current_month, horizon_months),
    )


def _fmt_nok(value: float) -> str:
    return _fmt_int(value) + " NOK/m²"


def _fmt_int(value: float) -> str:
    return f"{round(value):,}".replace(",", " ")


def _fmt_ym(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def format_projection(result: ProjectionResult, precision_disclaimer: str) -> str:
    lines = [f"Bydel: {result.bydel}"]

    if result.growth.warning and result.growth.annualized_rate is None:
        lines.append(f"⚠ {result.growth.warning}")
        lines.append(f"⚠ {precision_disclaimer}")
        return "\n".join(lines)

    g = result.growth
    stderr_str = (
        f" (±{g.annualized_rate_stderr * 100:.1f} pt)" if g.annualized_rate_stderr is not None else ""
    )
    lines.append(
        f"Annualised trend (regression on {g.n_points} points, {g.span_months} months): "
        f"{g.annualized_rate * 100:.1f}%/yr{stderr_str}"
    )
    lines.append(
        f"Latest data: {g.last_point['year_month']} "
        f"(trend value {_fmt_nok(g.fitted_last_price)}, "
        f"observed {_fmt_nok(g.last_point['price_per_sqm_avg'])})"
    )
    horizon_line = f"Horizon: {result.horizon_months} months from today"
    if result.delivery_month is not None:
        horizon_line += f" → delivery ~{_fmt_ym(result.delivery_month)}"
    lines.append(horizon_line)
    if result.data_age_months > 0:
        lines.append(
            f"  (latest data is {result.data_age_months} months old: "
            f"total extrapolation of {result.extrapolation_months} months)"
        )
    net = (1 + result.new_build_premium) * (1 + result.off_plan_risk_discount) - 1
    lines.append(
        f"New-build premium: {result.new_build_premium * 100:+.0f}%, "
        f"off-plan risk discount: {result.off_plan_risk_discount * 100:+.0f}% "
        f"(net {net * 100:+.1f}% over resale)"
    )
    lines.append("")
    lines.append(f"{'Average price/m² at delivery (NOK)':34} {'resale':>9} {'fair off-plan':>14}")
    for s in result.scenarios:
        rate_str = f"{s.annualized_rate * 100:.1f}%/yr"
        label_str = f"  {s.label.capitalize()} scenario ({rate_str})".ljust(34)
        lines.append(
            f"{label_str} {_fmt_int(s.resale_price_per_sqm):>9} "
            f"{_fmt_int(s.fair_off_plan_price_per_sqm):>14}"
        )
    lines.append(
        "Compare a developer's asking price/m² with the 'fair off-plan' column; "
        "'resale' is what a comparable existing home is expected to fetch."
    )

    if g.warning:
        lines.append(f"⚠ {g.warning}")

    lines.append(
        "⚠ Projection based on extrapolating the historical trend. "
        "Does not account for future interest rates or new local housing supply."
    )
    lines.append(f"⚠ {precision_disclaimer}")
    return "\n".join(lines)

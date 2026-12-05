# -*- coding: utf-8 -*-
"""
Projection pour achat sur plan (spec, "Logique métier — Partie 2").

Méthode de calcul de tendance : régression log-linéaire (moindres carrés de
log(prix) sur le temps en mois) sur TOUS les points de la fenêtre de
lookback, annualisée : taux = exp(12 × pente) - 1.

Pourquoi pas un simple taux composé premier/dernier point (version
précédente) : les séries par bydel sont trimestrielles et bruitées (±5% d'un
trimestre à l'autre). Un taux calculé sur deux points seulement dépend
fortement du trimestre choisi comme départ : décaler la fenêtre d'un seul
trimestre déplaçait le taux de 1 à 2,5 points selon le bydel, autant que la
largeur des scénarios bas/haut. La régression utilise tous les points et
reste correcte avec un espacement irrégulier, puisque l'abscisse est le
nombre réel de mois écoulés (pas un index de ligne). Pas de numpy : la
formule fermée tient en quelques lignes et se vérifie à la main.

La projection part de la valeur de la droite ajustée à la date du dernier
point (pas du dernier point brut, qui réintroduirait le bruit du dernier
trimestre), et l'horizon est compté à partir d'AUJOURD'HUI : les mois écoulés
entre la dernière donnée et aujourd'hui sont ajoutés à l'extrapolation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from typing import Any

from scripts.data_access import add_months, get_price_series, months_between, parse_year_month


@dataclass
class GrowthResult:
    annualized_rate: float | None  # None si non calculable
    n_points: int
    span_months: int
    first_point: dict[str, Any] | None
    last_point: dict[str, Any] | None
    warning: str | None
    # Valeur de la droite de tendance à la date du dernier point (base de la projection).
    fitted_last_price: float | None = None
    # Écart-type du taux annualisé (en fraction), None si < 3 points.
    annualized_rate_stderr: float | None = None


@dataclass
class ProjectionScenario:
    label: str
    annualized_rate: float
    price_per_sqm: float


@dataclass
class ProjectionResult:
    bydel: str
    growth: GrowthResult
    horizon_months: int
    discount: float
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
        return GrowthResult(None, 0, 0, None, None, "Aucune donnée disponible pour ce bydel.")

    last_date = parse_year_month(pts[-1]["year_month"])
    windowed = [
        p for p in pts if months_between(parse_year_month(p["year_month"]), last_date) <= lookback_months
    ]

    n = len(windowed)
    if n < 2:
        return GrowthResult(
            None, n, 0, windowed[0] if windowed else None, windowed[-1] if windowed else None,
            f"Historique insuffisant ({n} point(s) sur les {lookback_months} derniers mois) : "
            f"impossible de calculer une tendance. Ajoutez plus d'historique dans data/bydel_prices.csv "
            f"ou relancez scripts/fetch_data.py.",
        )

    first, last = windowed[0], windowed[-1]
    first_date = parse_year_month(first["year_month"])
    span_months = months_between(first_date, parse_year_month(last["year_month"]))

    if span_months <= 0:
        return GrowthResult(
            None, n, 0, first, last,
            "Tous les points disponibles ont la même période : impossible de calculer une tendance.",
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
        # propagation au premier ordre : d(exp(12s))/ds = 12·exp(12s)
        stderr = 12 * math.exp(12 * slope) * slope_se

    warning = None
    if n < min_reliable_points:
        warning = (
            f"Historique limité ({n} points sur {span_months} mois) : tendance à interpréter "
            f"avec prudence, l'écart-type d'un taux calculé sur si peu de points est élevé."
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
    """`horizon_months` est compté à partir de `today` (aujourd'hui par
    défaut), pas à partir de la dernière donnée disponible."""
    if horizon_months <= 0:
        raise ValueError("--horizon-months doit être strictement positif.")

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

    scenarios: list[ProjectionScenario] = []
    if growth.annualized_rate is not None and growth.fitted_last_price is not None:
        discount = on_plan_cfg["discount_default"]
        variance = on_plan_cfg["growth_rate_variance"]
        base_price = growth.fitted_last_price

        def extrapolate(annual_rate: float) -> float:
            if annual_rate <= -1:
                raise ValueError(
                    f"Taux de croissance annualisé ({annual_rate:.1%}) implique une baisse "
                    f"totale du marché : projection non fiable."
                )
            return base_price * (1 + annual_rate) ** (extrapolation_months / 12) * (1 + discount)

        for label, rate in (
            ("bas", growth.annualized_rate - variance),
            ("central", growth.annualized_rate),
            ("haut", growth.annualized_rate + variance),
        ):
            scenarios.append(ProjectionScenario(label, rate, extrapolate(rate)))

    return ProjectionResult(
        bydel=bydel,
        growth=growth,
        horizon_months=horizon_months,
        discount=on_plan_cfg["discount_default"],
        scenarios=scenarios,
        today=current_month,
        data_age_months=data_age_months,
        extrapolation_months=extrapolation_months,
        delivery_month=add_months(current_month, horizon_months),
    )


def _fmt_nok(value: float) -> str:
    return f"{round(value):,}".replace(",", " ") + " NOK/m²"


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
        f"Tendance annualisée (régression sur {g.n_points} points, {g.span_months} mois): "
        f"{g.annualized_rate * 100:.1f}%/an{stderr_str}"
    )
    lines.append(
        f"Dernière donnée: {g.last_point['year_month']} "
        f"(valeur de tendance {_fmt_nok(g.fitted_last_price)}, "
        f"observée {_fmt_nok(g.last_point['price_per_sqm_avg'])})"
    )
    horizon_line = f"Horizon: {result.horizon_months} mois à partir d'aujourd'hui"
    if result.delivery_month is not None:
        horizon_line += f" → livraison ~{_fmt_ym(result.delivery_month)}"
    lines.append(horizon_line)
    if result.data_age_months > 0:
        lines.append(
            f"  (dernière donnée vieille de {result.data_age_months} mois : "
            f"extrapolation totale de {result.extrapolation_months} mois)"
        )
    lines.append(f"Décote on-plan: {result.discount * 100:.0f}%")
    lines.append("")
    lines.append("Projection prix/m² moyen à la livraison:")
    for s in result.scenarios:
        rate_str = f"{s.annualized_rate * 100:.1f}%/an"
        label_str = f"Scénario {s.label} ({rate_str})".ljust(32)
        lines.append(f"  {label_str} {_fmt_nok(s.price_per_sqm)}")

    if g.warning:
        lines.append(f"⚠ {g.warning}")

    lines.append(
        "⚠ Projection basée sur extrapolation de tendance historique. "
        "Ne tient pas compte des taux d'intérêt futurs ni de l'offre neuve locale."
    )
    lines.append(f"⚠ {precision_disclaimer}")
    return "\n".join(lines)

# -*- coding: utf-8 -*-
"""
Projection pour achat sur plan (spec, "Logique métier — Partie 2").

Méthode de calcul de tendance retenue : taux de croissance composé (CAGR)
entre le premier et le dernier point disponible dans la fenêtre de lookback,
annualisé sur le nombre RÉEL de mois écoulés entre ces deux points.

Le spec laissait le choix entre régression log-linéaire et taux composé
moyen, à documenter. On prend le taux composé simple plutôt qu'une
régression parce que (1) les séries par bydel sont trimestrielles et
espacées irrégulièrement dans le CSV réel (voir data/bydel_prices_meta.json)
donc "36 derniers mois" doit se lire comme une fenêtre temporelle, pas un
nombre de lignes ; une CAGR sur premier/dernier point reste valide quel que
soit l'espacement, alors qu'une régression demanderait de gérer des poids
par écart temporel pour rester correcte ; (2) ça évite une dépendance numpy
pour un simple ajustement de droite ; (3) c'est trivial à vérifier à la main,
ce qui compte pour un outil "grossier" que l'utilisateur doit pouvoir
recalculer de tête.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from scripts.data_access import get_price_series


def _parse_year_month(year_month: str) -> date:
    year, month = year_month.split("-")
    return date(int(year), int(month), 1)


def _months_between(earlier: date, later: date) -> int:
    return (later.year - earlier.year) * 12 + (later.month - earlier.month)


@dataclass
class GrowthResult:
    annualized_rate: float | None  # None si non calculable
    n_points: int
    span_months: int
    first_point: dict[str, Any] | None
    last_point: dict[str, Any] | None
    warning: str | None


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


def compute_growth_rate(
    series: list[dict[str, Any]],
    lookback_months: int,
    min_reliable_points: int,
) -> GrowthResult:
    pts = sorted(series, key=lambda p: p["year_month"])
    if not pts:
        return GrowthResult(None, 0, 0, None, None, "Aucune donnée disponible pour ce bydel.")

    last_date = _parse_year_month(pts[-1]["year_month"])
    windowed = [
        p for p in pts if _months_between(_parse_year_month(p["year_month"]), last_date) <= lookback_months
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
    span_months = _months_between(_parse_year_month(first["year_month"]), _parse_year_month(last["year_month"]))

    if span_months <= 0:
        return GrowthResult(
            None, n, 0, first, last,
            "Tous les points disponibles ont la même période : impossible de calculer une tendance.",
        )

    ratio = last["price_per_sqm_median"] / first["price_per_sqm_median"]
    monthly_rate = ratio ** (1 / span_months) - 1
    annualized_rate = (1 + monthly_rate) ** 12 - 1

    warning = None
    if n < min_reliable_points:
        warning = (
            f"Historique limité ({n} points sur {span_months} mois) : tendance à interpréter "
            f"avec prudence, l'écart-type d'un taux calculé sur si peu de points est élevé."
        )

    return GrowthResult(annualized_rate, n, span_months, first, last, warning)


def project_apartment(
    *,
    bydel: str,
    horizon_months: int,
    config: dict[str, Any],
    bydel_data: dict[str, list[dict[str, Any]]],
) -> ProjectionResult:
    if horizon_months <= 0:
        raise ValueError("--horizon-months doit être strictement positif.")

    series = get_price_series(bydel_data, bydel)
    data_cfg = config["data"]
    on_plan_cfg = config["on_plan"]

    growth = compute_growth_rate(
        series,
        lookback_months=data_cfg["lookback_months_for_growth"],
        min_reliable_points=data_cfg.get("min_reliable_growth_points", 3),
    )

    scenarios: list[ProjectionScenario] = []
    if growth.annualized_rate is not None and growth.last_point is not None:
        discount = on_plan_cfg["discount_default"]
        variance = on_plan_cfg["growth_rate_variance"]
        last_price = growth.last_point["price_per_sqm_median"]

        def extrapolate(annual_rate: float) -> float:
            if annual_rate <= -1:
                raise ValueError(
                    f"Taux de croissance annualisé ({annual_rate:.1%}) implique une baisse "
                    f"totale du marché : projection non fiable."
                )
            return last_price * (1 + annual_rate) ** (horizon_months / 12) * (1 + discount)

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
    )


def _fmt_nok(value: float) -> str:
    return f"{round(value):,}".replace(",", " ") + " NOK/m²"


def format_projection(result: ProjectionResult, precision_disclaimer: str) -> str:
    lines = [f"Bydel: {result.bydel}"]

    if result.growth.warning and result.growth.annualized_rate is None:
        lines.append(f"⚠ {result.growth.warning}")
        lines.append(f"⚠ {precision_disclaimer}")
        return "\n".join(lines)

    lines.append(
        f"Croissance annualisée observée ({result.growth.span_months} derniers mois, "
        f"{result.growth.n_points} points): {result.growth.annualized_rate * 100:.1f}%/an"
    )
    lines.append(f"Horizon: {result.horizon_months} mois")
    lines.append(f"Décote on-plan: {result.discount * 100:.0f}%")
    lines.append("")
    lines.append("Projection prix/m² à la livraison:")
    for s in result.scenarios:
        rate_str = f"{s.annualized_rate * 100:.1f}%/an"
        label_str = f"Scénario {s.label} ({rate_str})".ljust(32)
        lines.append(f"  {label_str} {_fmt_nok(s.price_per_sqm)}")

    if result.growth.warning:
        lines.append(f"⚠ {result.growth.warning}")

    lines.append(
        "⚠ Projection basée sur extrapolation de tendance historique. "
        "Ne tient pas compte des taux d'intérêt futurs ni de l'offre neuve locale."
    )
    lines.append(f"⚠ {precision_disclaimer}")
    return "\n".join(lines)

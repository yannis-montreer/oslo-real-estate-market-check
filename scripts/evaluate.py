# -*- coding: utf-8 -*-
"""
Logique de scoring pour un appartement donné (spec, "Logique métier — Partie 1").

Séparation volontaire calcul / affichage : `evaluate_apartment()` ne fait que
des calculs sur des données déjà chargées et retourne une structure ; le
formatage texte est dans `format_evaluation()`. Ça rend les calculs testables
sans dépendre du CSV réel ni de la sortie console (voir tests/test_evaluate.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from scripts.data_access import get_latest_price_point

# Écart (en %) en-deçà duquel on considère le prix "aligné" plutôt que
# franchement au-dessus/en-dessous. Voir config.yaml: data.verdict_neutral_band_pct.
DEFAULT_NEUTRAL_BAND_PCT = 3.0


@dataclass
class AppliedAdjustment:
    label: str
    pct: float  # fraction, ex. 0.03 pour +3%


@dataclass
class EvaluationResult:
    bydel: str
    median_price: float
    median_period: str
    median_source: str
    price_per_sqm_input: float
    applied_adjustments: list[AppliedAdjustment]
    adjusted_reference: float
    raw_delta_pct: float
    adjusted_delta_pct: float
    verdict_label: str
    is_fallback_source: bool
    neutral_band_pct: float = DEFAULT_NEUTRAL_BAND_PCT
    warnings: list[str] = field(default_factory=list)


def compute_adjustments(
    adjustments_cfg: dict[str, float],
    *,
    elevator: bool | None = None,
    balcony: bool | None = None,
    floor: int | None = None,
    top_floor_view: bool | None = None,
    built_year: int | None = None,
    renovated: bool | None = None,
) -> list[AppliedAdjustment]:
    """Traduit les flags qualitatifs en liste d'ajustements applicables.

    Chaque facteur du spec devient une condition ici. Deux flags optionnels
    (`top_floor_view`, `renovated`) s'ajoutent aux quatre nommés dans le spec
    (`--floor`, `--elevator`, `--balcony`, `--built-year`) : sans eux, deux des
    six règles de config.yaml (dernier étage+vue, rénové) ne seraient jamais
    atteignables depuis la CLI. Voir README, "Écarts par rapport au spec".
    """
    applied: list[AppliedAdjustment] = []

    if elevator:
        applied.append(AppliedAdjustment("ascenseur", adjustments_cfg["elevator"]))
    if balcony:
        applied.append(AppliedAdjustment("balcon", adjustments_cfg["balcony"]))
    if floor is not None and floor == 0:
        applied.append(AppliedAdjustment("rez-de-chaussée", adjustments_cfg["ground_floor"]))
    if top_floor_view:
        applied.append(
            AppliedAdjustment("dernier étage + vue dégagée", adjustments_cfg["top_floor_view"])
        )

    # "rénové OU construit après 2015" -> une seule des deux règles
    # année-construction peut s'appliquer, jamais les deux à la fois.
    if renovated or (built_year is not None and built_year > 2015):
        applied.append(
            AppliedAdjustment("rénové/récent", adjustments_cfg["renovated_or_recent"])
        )
    elif built_year is not None and built_year < 1960:
        applied.append(
            AppliedAdjustment("ancien non rénové", adjustments_cfg["old_no_renovation"])
        )

    return applied


def compute_size_adjustment(
    adjustments_cfg: dict[str, Any], sqm: float
) -> AppliedAdjustment | None:
    """Effet de taille : les petites surfaces se vendent plus cher au m² que les
    grandes, à peu près partout. Contrairement aux ajustements qualitatifs,
    celui-ci n'a pas besoin de flag CLI dédié : --sqm est déjà obligatoire,
    donc on le calcule systématiquement (voir README, "Écarts par rapport au
    spec").

    Courbe lisse plutôt que des paliers, pour éviter un effet de seuil
    artificiel entre par ex. 49m² et 51m² :

        ajustement = (size_reference_sqm / sqm) ** size_elasticity - 1

    `size_reference_sqm` est la taille "neutre" (ajustement nul), et
    `size_elasticity` contrôle la force de l'effet. Ce sont des valeurs de
    départ heuristiques, PAS calibrées statistiquement sur nos données — on
    n'a aucune donnée de taille dans data/bydel_prices.csv, juste un prix/m²
    médian par bydel. SSB publie un vrai coefficient log(surface) empirique
    (table 14737, "Modell for beregning av boligverdi") ventilé par
    grunnkrets/type/âge, mais l'exploiter correctement demanderait une table
    de correspondance grunnkrets→bydel et une lecture attentive de leur
    modèle log-linéaire — plus de rigueur que ce que la V1 "grossière" vise.
    Piste documentée pour une V2 plus poussée.

    Retourne None si les clés de config sont absentes ou si l'élasticité est
    nulle (façon de désactiver l'ajustement sans toucher au code : mettre
    `size_elasticity: 0` dans config.yaml).
    """
    reference = adjustments_cfg.get("size_reference_sqm")
    elasticity = adjustments_cfg.get("size_elasticity")
    if not reference or not elasticity or sqm <= 0:
        return None
    pct = (reference / sqm) ** elasticity - 1
    return AppliedAdjustment(f"taille {sqm:.0f}m²", pct)


def _verdict_label(delta_pct: float, neutral_band_pct: float) -> str:
    if abs(delta_pct) <= neutral_band_pct:
        return "ALIGNÉ SUR"
    return "AU-DESSUS DU" if delta_pct > 0 else "EN-DESSOUS DU"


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
) -> EvaluationResult:
    if sqm <= 0:
        raise ValueError("La superficie (--sqm) doit être strictement positive.")
    if price <= 0:
        raise ValueError("Le prix (--price) doit être strictement positif.")

    latest = get_latest_price_point(bydel_data, bydel)
    median_price = latest["price_per_sqm_median"]
    median_source = latest["source"]

    price_per_sqm_input = price / sqm
    raw_delta_pct = (price_per_sqm_input - median_price) / median_price * 100

    qualitative = compute_adjustments(
        config["adjustments"],
        elevator=elevator,
        balcony=balcony,
        floor=floor,
        top_floor_view=top_floor_view,
        built_year=built_year,
        renovated=renovated,
    )
    size_adjustment = compute_size_adjustment(config["adjustments"], sqm)
    applied = ([size_adjustment] if size_adjustment is not None else []) + qualitative
    total_adjustment_pct = sum(a.pct for a in applied)
    adjusted_reference = median_price * (1 + total_adjustment_pct)
    adjusted_delta_pct = (price_per_sqm_input - adjusted_reference) / adjusted_reference * 100

    neutral_band = config.get("data", {}).get("verdict_neutral_band_pct", DEFAULT_NEUTRAL_BAND_PCT)
    verdict = _verdict_label(adjusted_delta_pct, neutral_band)

    warnings: list[str] = []
    is_fallback = "fallback" in median_source
    if is_fallback:
        warnings.append(
            f"'{bydel}' n'est pas découpé individuellement par la source de données. "
            f"La moyenne Oslo globale est utilisée comme proxy (voir data/bydel_prices_meta.json)."
        )
    if not qualitative:
        warnings.append(
            "Aucun flag qualitatif fourni (--floor/--elevator/--balcony/--built-year/"
            "--top-floor-view/--renovated) : seuls le prix/m² du quartier et l'ajustement "
            "de taille automatique entrent dans la référence ci-dessous."
        )

    return EvaluationResult(
        bydel=bydel,
        median_price=median_price,
        median_period=latest["year_month"],
        median_source=median_source,
        price_per_sqm_input=price_per_sqm_input,
        applied_adjustments=applied,
        adjusted_reference=adjusted_reference,
        raw_delta_pct=raw_delta_pct,
        adjusted_delta_pct=adjusted_delta_pct,
        verdict_label=verdict,
        is_fallback_source=is_fallback,
        neutral_band_pct=neutral_band,
        warnings=warnings,
    )


def _fmt_nok(value: float) -> str:
    return f"{round(value):,}".replace(",", " ") + " NOK"


def format_evaluation(result: EvaluationResult, precision_disclaimer: str) -> str:
    lines = [
        f"Bydel: {result.bydel}",
        f"Prix/m² médian du quartier: {_fmt_nok(result.median_price)} (données {result.median_period})",
        f"Prix/m² de l'appartement: {_fmt_nok(result.price_per_sqm_input)}",
    ]

    has_adjustments = bool(result.applied_adjustments)
    if has_adjustments:
        detail = ", ".join(f"{a.label} {a.pct * 100:+.0f}%" for a in result.applied_adjustments)
        lines.append(f"Référence ajustée ({detail}): {_fmt_nok(result.adjusted_reference)}")
        lines.append("")
        lines.append(
            f"Verdict: {result.verdict_label} marché ajusté, d'environ {result.adjusted_delta_pct:+.0f}%"
        )
        lines.append(f"(comparaison brute au quartier seul: {result.raw_delta_pct:+.0f}%)")
    else:
        lines.append("")
        lines.append(
            f"Verdict: {result.verdict_label} marché du quartier, d'environ {result.raw_delta_pct:+.0f}%"
        )

    for w in result.warnings:
        lines.append(f"⚠ {w}")

    lines.append(f"⚠ {precision_disclaimer}")
    return "\n".join(lines)

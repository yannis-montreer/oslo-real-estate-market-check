# -*- coding: utf-8 -*-
"""
Chargement de config.yaml et data/bydel_prices.csv, et résolution du nom de
bydel demandé en CLI. Module partagé par evaluate.py, project_growth.py et
cli.py — pas dans l'arborescence du spec initial, ajouté pour éviter de
dupliquer ce chargement dans les deux scripts (voir README, section
"Écarts par rapport au spec").

Toutes les lectures de fichiers texte forcent encoding="utf-8" explicitement :
sur Windows, l'encodage par défaut de open() n'est PAS utf-8 (souvent
cp1252), ce qui casse sur les caractères norvégiens (Grünerløkka, Østensjø,
Søndre Nordstrand...) sans ce paramètre.
"""
from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml


class UnknownBydelError(ValueError):
    """Levée quand le bydel demandé ne fait pas partie de la liste connue."""

    def __init__(self, requested: str, available: list[str]):
        self.requested = requested
        self.available = available
        available_str = ", ".join(sorted(available))
        super().__init__(
            f"Bydel inconnu : '{requested}'. Bydels disponibles : {available_str}"
        )


class NoDataForBydelError(ValueError):
    """Levée quand le bydel est valide (dans config.yaml) mais absent du CSV."""

    def __init__(self, bydel: str):
        self.bydel = bydel
        super().__init__(
            f"Bydel '{bydel}' reconnu mais aucune donnée chargée depuis "
            f"data/bydel_prices.csv. Lancez scripts/fetch_data.py ou ajoutez "
            f"des lignes manuellement."
        )


def load_config(config_path: Path) -> dict[str, Any]:
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def canonical_bydel_names(config: dict[str, Any]) -> list[str]:
    return [b["name"] for b in config["bydels"]]


# Nom de colonne du prix/m² dans data/bydel_prices.csv. La source
# (Nordvikbolig, champ `snittKvmPris`) publie une MOYENNE (« snitt »), pas une
# médiane : l'ancien nom `price_per_sqm_median` était trompeur. Il reste
# accepté en lecture pour ne pas casser un CSV édité à la main.
PRICE_COLUMN = "price_per_sqm_avg"
LEGACY_PRICE_COLUMN = "price_per_sqm_median"


def load_bydel_prices(csv_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Retourne {bydel: [ {year_month, price_per_sqm_avg, source}, ... ]}."""
    data: dict[str, list[dict[str, Any]]] = {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bydel = row["bydel"]
            raw_price = row.get(PRICE_COLUMN) or row.get(LEGACY_PRICE_COLUMN)
            if raw_price is None:
                raise ValueError(
                    f"{csv_path}: colonne '{PRICE_COLUMN}' introuvable (ligne {reader.line_num})."
                )
            data.setdefault(bydel, []).append(
                {
                    "year_month": row["year_month"],
                    "price_per_sqm_avg": float(raw_price),
                    "source": row["source"],
                }
            )
    for points in data.values():
        points.sort(key=lambda p: p["year_month"])
    return data


def resolve_bydel_name(requested: str, config: dict[str, Any]) -> str:
    """Fait correspondre `requested` (insensible à la casse) à un nom canonique.

    Lève UnknownBydelError avec la liste complète si aucune correspondance.
    """
    available = canonical_bydel_names(config)
    requested_norm = requested.strip().lower()
    for name in available:
        if name.lower() == requested_norm:
            return name
    raise UnknownBydelError(requested, available)


def get_price_series(
    bydel_data: dict[str, list[dict[str, Any]]], bydel_name: str
) -> list[dict[str, Any]]:
    series = bydel_data.get(bydel_name)
    if not series:
        raise NoDataForBydelError(bydel_name)
    return series


def load_meta(meta_path: Path) -> dict[str, Any] | None:
    if not meta_path.exists():
        return None
    with open(meta_path, encoding="utf-8") as f:
        return json.load(f)


def parse_year_month(year_month: str) -> date:
    year, month = year_month.split("-")[:2]
    return date(int(year), int(month), 1)


def months_between(earlier: date, later: date) -> int:
    return (later.year - earlier.year) * 12 + (later.month - earlier.month)


def add_months(d: date, months: int) -> date:
    total = d.year * 12 + (d.month - 1) + months
    return date(total // 12, total % 12 + 1, 1)

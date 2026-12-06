# -*- coding: utf-8 -*-
"""
Loading of config.yaml and data/bydel_prices.csv, plus resolution of the
bydel name given on the command line. Shared by evaluate.py,
project_growth.py and cli.py — not part of the original spec's file layout,
added to avoid duplicating this loading code in both scripts (see README,
"Deviations from the spec").

Every text-file read forces encoding="utf-8" explicitly: on Windows the
default encoding of open() is NOT utf-8 (often cp1252), which breaks on
Norwegian characters (Grünerløkka, Østensjø, Søndre Nordstrand...) without
this parameter.
"""
from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml


class UnknownBydelError(ValueError):
    """Raised when the requested bydel is not in the known list."""

    def __init__(self, requested: str, available: list[str]):
        self.requested = requested
        self.available = available
        available_str = ", ".join(sorted(available))
        super().__init__(
            f"Unknown bydel: '{requested}'. Available bydels: {available_str}"
        )


class MissingDataError(FileNotFoundError):
    """Raised when the local data has not been downloaded yet. The data lives
    in data/, is created by scripts/fetch_data.py and is never committed."""

    def __init__(self, path: Path):
        self.path = path
        super().__init__(
            f"No data yet ({path} not found). Run `python scripts/fetch_data.py` "
            f"once to download it."
        )


class NoDataForBydelError(ValueError):
    """Raised when the bydel is valid (in config.yaml) but missing from the CSV."""

    def __init__(self, bydel: str):
        self.bydel = bydel
        super().__init__(
            f"Bydel '{bydel}' is known but no data was loaded from "
            f"data/bydel_prices.csv. Run scripts/fetch_data.py or add "
            f"rows manually."
        )


def load_config(config_path: Path) -> dict[str, Any]:
    with open(config_path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def canonical_bydel_names(config: dict[str, Any]) -> list[str]:
    return [b["name"] for b in config["bydels"]]


# Name of the price/m² column in data/bydel_prices.csv. The source
# (Nordvikbolig, field `snittKvmPris`) publishes an AVERAGE ("snitt"), not a
# median: the former name `price_per_sqm_median` was misleading. It is still
# accepted when reading so that a hand-edited CSV keeps working.
PRICE_COLUMN = "price_per_sqm_avg"
LEGACY_PRICE_COLUMN = "price_per_sqm_median"


def load_bydel_prices(csv_path: Path) -> dict[str, list[dict[str, Any]]]:
    """Return {bydel: [ {year_month, price_per_sqm_avg, source}, ... ]}.

    Raises MissingDataError if the file has not been downloaded yet."""
    if not Path(csv_path).exists():
        raise MissingDataError(Path(csv_path))
    data: dict[str, list[dict[str, Any]]] = {}
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            bydel = row["bydel"]
            raw_price = row.get(PRICE_COLUMN) or row.get(LEGACY_PRICE_COLUMN)
            if raw_price is None:
                raise ValueError(
                    f"{csv_path}: column '{PRICE_COLUMN}' not found (line {reader.line_num})."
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
    """Match `requested` (case-insensitive) to a canonical name.

    Raises UnknownBydelError with the full list if nothing matches.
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

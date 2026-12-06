# -*- coding: utf-8 -*-
"""
Compares an apartment with the FINN.no listings currently for sale in the same
bydel (latest snapshot in data/finn_listings.csv, see scripts/fetch_finn.py).

These are ASKING prices, not sale prices: in Oslo an apartment can sell
noticeably above or below its asking price. Prices are compared as TOTAL
price per m² (asking price + the unit's share of joint debt), so that
co-ops (andel/aksje) with large shared debt compare fairly with freehold
(selveier) apartments. The comparison is shown as extra information and
does not change the evaluate verdict.
"""
from __future__ import annotations

import csv
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class FinnComparison:
    snapshot_date: str
    bydel: str
    n_bydel: int
    median_bydel: float
    n_similar: int
    median_similar: float | None
    similar_min_sqm: float
    similar_max_sqm: float


def load_latest_snapshot(csv_path: Path) -> list[dict[str, Any]]:
    """Rows of the most recent snapshot, or [] if there is no file."""
    if not Path(csv_path).exists():
        return []
    with open(csv_path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return []
    latest = max(r["fetched_date"] for r in rows)
    return [r for r in rows if r["fetched_date"] == latest]


def compare_with_listings(
    rows: list[dict[str, Any]],
    bydel: str,
    sqm: float,
    tolerance: float = 0.20,
    min_similar: int = 5,
) -> FinnComparison | None:
    in_bydel = [r for r in rows if r["bydel"] == bydel]
    if not in_bydel:
        return None
    lo, hi = sqm * (1 - tolerance), sqm * (1 + tolerance)
    similar = [r for r in in_bydel if lo <= float(r["sqm"]) <= hi]
    return FinnComparison(
        snapshot_date=in_bydel[0]["fetched_date"],
        bydel=bydel,
        n_bydel=len(in_bydel),
        median_bydel=statistics.median(float(r["price_per_sqm_total"]) for r in in_bydel),
        n_similar=len(similar),
        median_similar=(
            statistics.median(float(r["price_per_sqm_total"]) for r in similar)
            if len(similar) >= min_similar else None
        ),
        similar_min_sqm=lo,
        similar_max_sqm=hi,
    )


def _nok(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def format_comparison(c: FinnComparison, price: float, sqm: float) -> str:
    own = price / sqm
    ref = c.median_similar if c.median_similar is not None else c.median_bydel
    diff = (own / ref - 1) * 100
    lines = [
        f"\nFINN.no asking prices now ({c.snapshot_date}, {c.n_bydel} apartments for sale in {c.bydel}):",
        f"  median, whole bydel:  {_nok(c.median_bydel)} NOK/m²",
    ]
    if c.median_similar is not None:
        lines.append(
            f"  median, similar size ({c.similar_min_sqm:.0f}–{c.similar_max_sqm:.0f} m², "
            f"{c.n_similar} listings): {_nok(c.median_similar)} NOK/m²"
        )
    else:
        lines.append(f"  similar size: only {c.n_similar} listings, too few to compare")
    lines.append(
        f"  this apartment: {_nok(own)} NOK/m² ({diff:+.0f}% vs "
        f"{'similar size' if c.median_similar is not None else 'whole bydel'})"
    )
    lines.append(
        "  Asking prices incl. shared debt, not sale prices. Indicative only, "
        "does not change the verdict above."
    )
    return "\n".join(lines)

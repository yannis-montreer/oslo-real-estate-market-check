# -*- coding: utf-8 -*-
"""
Same-property comparison for `evaluate --address`.

1. The address is looked up in Kartverket's open address API (no key): it
   gives the property ID in the matrikkel (kommune-gårdsnummer-bruksnummer,
   e.g. 301-83-224), the flat numbers (H0101 ...) and coordinates.
2. FINN.no listings on the same property (same building or same co-op
   plot), from the latest snapshot, are compared with what the model
   expects for each of them: the FINN area's median asking price per m²,
   corrected for size and for the same features as `evaluate` (floor,
   elevator, balcony, year built, view, parking).
3. If those flats are asked, say, 10% above what the model expects, the
   building itself is probably worth more than the area average (condition,
   street, light...). Part of that, not all, is applied to the flat being
   evaluated: with n listings the weight is n·s / (1 + (n-1)·s), where s is
   the share of the price spread that flats on one property have in common
   (`same_property.shared_share`, measured by scripts/calibrate_finn.py).

Asking prices, not sale prices: this measures how the building is priced
compared with its area, which asking prices show fairly well.
"""
from __future__ import annotations

import csv
import math
import statistics
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from scripts.evaluate import compute_adjustments, compute_size_adjustment


@dataclass
class AddressInfo:
    text: str
    property_key: str            # "301-83-224": kommune-gnr-bnr, as in finn_details.csv
    units: list[str]
    lat: float | None
    lon: float | None


@dataclass
class PropertyListing:
    finnkode: str
    address: str
    floor: int | None            # FINN floor, counted from 1
    sqm: float
    price_per_sqm: float
    expected_per_sqm: float
    is_this_flat: bool = False

    @property
    def gap(self) -> float:
        return self.price_per_sqm / self.expected_per_sqm - 1


@dataclass
class SameProperty:
    address: AddressInfo
    listings: list[PropertyListing] = field(default_factory=list)
    adjustment: float | None = None      # applied to the reference, e.g. 0.05
    raw_gap: float | None = None         # average gap of the listings
    weight: float | None = None


def property_key(cadastre: str) -> str | None:
    """'301-85-154-14' -> '301-85-154' (kommune-gnr-bnr)."""
    parts = [p for p in str(cadastre or "").split("-") if p != ""]
    if len(parts) < 3:
        return None
    try:
        return "-".join(str(int(p)) for p in parts[:3])
    except ValueError:
        return None


def lookup_address(address: str, cfg: dict[str, Any], get: Callable[..., Any]) -> AddressInfo | None:
    """First match in the municipality, or None if the address is unknown."""
    resp = get(
        cfg["url"],
        params={"sok": address, "kommunenummer": cfg.get("kommunenummer", "0301"),
                "treffPerSide": 5, "utkoordsys": 4258},
        headers={"User-Agent": cfg["user_agent"]},
        timeout=20,
    )
    resp.raise_for_status()
    hits = resp.json().get("adresser") or []
    if not hits:
        return None
    wanted = address.strip().lower()
    hit = next((h for h in hits if str(h.get("adressetekst", "")).lower() == wanted), hits[0])
    key = property_key(f"{hit['kommunenummer']}-{hit['gardsnummer']}-{hit['bruksnummer']}")
    if key is None:
        return None
    point = hit.get("representasjonspunkt") or {}
    return AddressInfo(
        text=hit.get("adressetekst", address),
        property_key=key,
        units=list(hit.get("bruksenhetsnummer") or []),
        lat=point.get("lat"),
        lon=point.get("lon"),
    )


def load_details(path: Path) -> dict[str, dict[str, str]]:
    if not Path(path).exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        return {r["finnkode"]: r for r in csv.DictReader(f)}


def _int(x: Any) -> int | None:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def expected_per_sqm(
    row: dict[str, str], detail: dict[str, str], area_median: float,
    config: dict[str, Any], reference_sqm: float | None,
) -> float:
    """What the model expects for a FINN listing: its area's median asking
    price per m², with the same size and feature adjustments as evaluate."""
    adj = config["adjustments"]
    fac = {f.strip() for f in str(detail.get("facilities", "")).split("|")}
    floor = _int(detail.get("floor"))
    pcts = [a.pct for a in compute_adjustments(
        adj,
        elevator=row.get("elevator") == "yes" or "Heis" in fac,
        balcony=row.get("balcony") == "yes" or "Balkong/Terrasse" in fac,
        floor=None if floor is None else floor - 1,      # FINN counts from 1
        top_floor_view="Utsikt" in fac,
        built_year=_int(detail.get("construction_year")),
        renovated=None,
        parking="Garasje/P-plass" in fac,
    )]
    size = compute_size_adjustment(adj, float(row["sqm"]), reference_sqm)
    if size is not None:
        pcts.append(size.pct)
    return area_median * (1 + sum(pcts))


def compare(
    info: AddressInfo, rows: list[dict[str, str]], details: dict[str, dict[str, str]],
    config: dict[str, Any], reference_sqm: float | None,
    price: float | None = None, sqm: float | None = None,
) -> SameProperty:
    """Listings on the same property and the adjustment they suggest."""
    result = SameProperty(info)
    by_area: dict[str, list[float]] = {}
    for r in rows:
        try:
            by_area.setdefault(r["finn_area"], []).append(float(r["price_per_sqm_total"]))
        except (KeyError, ValueError):
            continue
    for r in rows:
        d = details.get(r["finnkode"])
        if d is None or property_key(d.get("cadastre", "")) != info.property_key:
            continue
        try:
            ppsqm, area_sqm = float(r["price_per_sqm_total"]), float(r["sqm"])
            total = float(r["total_price"] or 0)
        except (KeyError, ValueError):
            continue
        if area_sqm <= 0 or r["finn_area"] not in by_area:
            continue
        median = statistics.median(by_area[r["finn_area"]])
        this = (price is not None and sqm is not None and abs(area_sqm - sqm) <= 1
                and total > 0 and abs(total / price - 1) <= 0.01)
        result.listings.append(PropertyListing(
            finnkode=r["finnkode"], address=r.get("address", ""), floor=_int(d.get("floor")),
            sqm=area_sqm, price_per_sqm=ppsqm,
            expected_per_sqm=expected_per_sqm(r, d, median, config, reference_sqm),
            is_this_flat=this,
        ))
    others = [x for x in result.listings if not x.is_this_flat]
    if others:
        cfg = config.get("same_property", {})
        s = float(cfg.get("shared_share", 0.5))
        cap = float(cfg.get("max_adjustment", 0.20))
        n = len(others)
        mean_log = sum(math.log(x.price_per_sqm / x.expected_per_sqm) for x in others) / n
        weight = n * s / (1 + (n - 1) * s)
        result.raw_gap = math.exp(mean_log) - 1
        result.weight = weight
        result.adjustment = max(-cap, min(cap, math.exp(weight * mean_log) - 1))
    return result


def _nok(x: float) -> str:
    return f"{x:,.0f}".replace(",", " ")


def format_same_property(sp: SameProperty) -> str:
    a = sp.address
    head = f"\nSame property: {a.text} = matrikkel {a.property_key}"
    if a.units:
        head += f" ({len(a.units)} flats: {', '.join(a.units[:8])}{' …' if len(a.units) > 8 else ''})"
    lines = [head]
    if not sp.listings:
        lines.append("  No other flat on this property in the latest FINN snapshot: no correction.")
        return "\n".join(lines)
    lines.append("  For sale on FINN now (asking price incl. shared debt, vs what the model expects for each):")
    for x in sorted(sp.listings, key=lambda x: (x.floor or 0, x.sqm)):
        floor = f"floor {x.floor}" if x.floor is not None else "floor ?"
        tag = "  <- this listing, left out" if x.is_this_flat else ""
        lines.append(
            f"  - {x.address.replace(', Oslo', '')}, {floor}, {x.sqm:.0f} m²: "
            f"{_nok(x.price_per_sqm)} NOK/m², {x.gap:+.0%} vs expected{tag}"
        )
    if sp.adjustment is None:
        lines.append("  Only this listing itself is on FINN: no correction.")
    else:
        lines.append(
            f"  On average {sp.raw_gap:+.0%} vs expected; {sp.weight:.0%} of that is applied "
            f"to the reference above ({sp.adjustment:+.0%})."
        )
    return "\n".join(lines)

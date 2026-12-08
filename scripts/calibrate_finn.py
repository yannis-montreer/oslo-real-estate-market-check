# -*- coding: utf-8 -*-
"""
Measures the price effect of each apartment feature from the FINN.no data,
to replace the hand-picked starting values in config.yaml (`adjustments`).

Method: a hedonic regression on the latest snapshot. For every apartment
with details:

    log(total price per m²) = FINN area + b·log(m²) + floor + year built
                              + elevator + balcony + energy label + ...

The FINN area term (26 areas, finer than the 15 bydels) absorbs location,
so each other coefficient is "what this feature is worth compared with an
otherwise similar apartment in the same area". exp(b) - 1 is the effect in %.

These are ASKING prices. Asking and sale prices differ in level, but the
relative effects (what a balcony adds, etc.) are close, which is all this
script measures. The level still comes from the sold-price statistics.

The script only REPORTS: it prints the measured effects next to the current
config values and writes data/calibration_report.md. Nothing in config.yaml
is changed; copy the values you agree with by hand.

Usage:
    python scripts/calibrate_finn.py
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LISTINGS_CSV = PROJECT_ROOT / "data" / "finn_listings.csv"
DETAILS_CSV = PROJECT_ROOT / "data" / "finn_details.csv"
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
REPORT_PATH = PROJECT_ROOT / "data" / "calibration_report.md"
NOISE_CSV = PROJECT_ROOT / "data" / "finn_noise.csv"

# Sanity bounds: outside these the row is almost certainly a data error
# (parking space, plot, typo) rather than an apartment.
MIN_SQM, MAX_SQM = 15, 300
MIN_PPSQM, MAX_PPSQM = 20_000, 300_000

# Binary features: (name, label, config key it calibrates or None, note).
FEATURES: list[tuple[str, str, str | None, str]] = [
    ("elevator", "Elevator", "elevator",
     "any building height (config: only buildings with >3 floors)"),
    ("balcony", "Balcony / terrace", "balcony", ""),
    ("ground_floor", "Ground floor (floor ≤ 1)", "ground_floor", "vs floors 2-4"),
    ("high_floor", "Floor 5 or higher", "high_floor", "vs floors 2-4 (FINN floors count from 1)"),
    ("view", "View (FINN tag 'Utsikt')", "top_floor_view",
     "any floor with a view (--view)"),
    ("built_2015_plus", "Built 2015 or later", "new_build", ""),
    ("built_pre_1960", "Built before 1960", "old_no_renovation",
     "all old buildings, renovated or not (config: not renovated)"),
    ("quiet", "Quiet (FINN tag 'Rolig')", None, ""),
    ("roof_terrace", "Roof terrace", None, ""),
    ("parking", "Garage / parking", "parking", ""),
    ("energy_ab", "Energy label A-B", None, "vs C-D"),
    ("energy_efg", "Energy label E-G", None, "vs C-D"),
    ("energy_missing", "No energy label", None, "vs C-D"),
    ("coop", "Co-op (andel/aksje)", None, "vs freehold; price incl. shared debt"),
]

# Only used when data/finn_noise.csv exists (scripts/fetch_noise.py).
NOISE_FEATURES: list[tuple[str, str, str | None, str]] = [
    ("noise_55", "Road noise 55-64 dB", "road_noise_55", "vs below 55 dB (Lden at the address)"),
    ("noise_65", "Road noise 65 dB or more", "road_noise_65", "vs below 55 dB (Lden at the address)"),
]


def active_features(data: list[dict[str, Any]]) -> list[tuple[str, str, str | None, str]]:
    return FEATURES + (NOISE_FEATURES if data and "noise_65" in data[0] else [])


def _int(x: str) -> int | None:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return None


def latest_rows(path: Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        return []
    latest = max(r["fetched_date"] for r in rows)
    return [r for r in rows if r["fetched_date"] == latest]


def load_details(path: Path) -> dict[str, dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return {r["finnkode"]: r for r in csv.DictReader(f)}


def load_noise(path: Path) -> dict[tuple[str, str], int] | None:
    """Road-noise level (Lden dB, 0 = below 55) by coordinates, or None if
    the noise lookup has not been run."""
    if not path.exists():
        return None
    with open(path, newline="", encoding="utf-8") as f:
        return {k: int(r["lden_db"]) for r in csv.DictReader(f)
                if r["lden_db"] != "" and (k := _coord_key(r))}


def _coord_key(r: dict[str, str]) -> tuple[str, str] | None:
    try:
        return f"{float(r['lat']):.4f}", f"{float(r['lon']):.4f}"
    except (KeyError, TypeError, ValueError):
        return None


def build_dataset(
    listings: list[dict[str, str]], details: dict[str, dict[str, str]],
    noise: dict[tuple[str, str], int] | None = None,
) -> list[dict[str, Any]]:
    """One clean record per apartment found in both files. Rows missing
    floor or year built, or outside the sanity bounds, are left out. With
    `noise`, rows without a noise lookup are left out too."""
    out = []
    for r in listings:
        d = details.get(r["finnkode"])
        if d is None:
            continue
        lden = None
        if noise is not None:
            lden = noise.get(_coord_key(r))
            if lden is None:
                continue
        sqm, ppsqm = _int(r["sqm"]), _int(r["price_per_sqm_total"])
        floor, year = _int(d["floor"]), _int(d["construction_year"])
        if None in (sqm, ppsqm, floor, year):
            continue
        if not (MIN_SQM <= sqm <= MAX_SQM and MIN_PPSQM <= ppsqm <= MAX_PPSQM):
            continue
        fac = {f.strip() for f in d["facilities"].split("|")}
        label = d["energy_label"].strip().upper()
        out.append({
            "finnkode": r["finnkode"],
            "area": r["finn_area"],
            "property": "-".join(str(d.get("cadastre", "")).split("-")[:3]),
            "sqm": sqm,
            "ppsqm": ppsqm,
            "elevator": int(r["elevator"] == "yes" or "Heis" in fac),
            "balcony": int(r["balcony"] == "yes" or "Balkong/Terrasse" in fac),
            "ground_floor": int(floor <= 1),
            "high_floor": int(floor >= 5),
            "view": int("Utsikt" in fac),
            "built_2015_plus": int(year >= 2015),
            "built_pre_1960": int(year < 1960),
            "quiet": int("Rolig" in fac),
            "roof_terrace": int("Takterrasse" in fac),
            "parking": int("Garasje/P-plass" in fac),
            "energy_ab": int(label in ("A", "B")),
            "energy_efg": int(label in ("E", "F", "G")),
            "energy_missing": int(label == ""),
            "coop": int(d["ownership_type"].strip() in ("Andel", "Aksje")),
        })
        if lden is not None:
            out[-1]["noise_55"] = int(55 <= lden < 65)
            out[-1]["noise_65"] = int(lden >= 65)
    return out


def design_matrix(data: list[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray, list[str]]:
    areas = sorted({r["area"] for r in data})
    feats = active_features(data)
    names = ["const", "log_sqm"] + [f[0] for f in feats] + [f"area:{a}" for a in areas[1:]]
    X = np.array([
        [1.0, math.log(r["sqm"])] + [float(r[f[0]]) for f in feats]
        + [float(r["area"] == a) for a in areas[1:]]
        for r in data
    ])
    y = np.log(np.array([r["ppsqm"] for r in data], dtype=float))
    return X, y, names


@dataclass
class Fit:
    coef: np.ndarray
    se: np.ndarray       # heteroskedasticity-robust (HC1)
    r2: float
    resid_sd: float      # in log points


def fit_ols(X: np.ndarray, y: np.ndarray) -> Fit:
    n, k = X.shape
    xtx_inv = np.linalg.pinv(X.T @ X)
    coef = xtx_inv @ X.T @ y
    resid = y - X @ coef
    meat = X.T @ (X * (resid ** 2)[:, None])
    cov = xtx_inv @ meat @ xtx_inv * n / max(n - k, 1)
    r2 = 1 - (resid @ resid) / ((y - y.mean()) @ (y - y.mean()))
    return Fit(coef, np.sqrt(np.clip(np.diag(cov), 0, None)), float(r2), float(resid.std(ddof=k)))


def cross_validate(
    X: np.ndarray, y: np.ndarray, area_idx: np.ndarray, folds: int = 5, seed: int = 0
) -> tuple[float, float]:
    """Median absolute % error on held-out apartments: (full model,
    baseline = median price/m² of the apartment's FINN area)."""
    rng = np.random.default_rng(seed)
    fold = rng.permutation(len(y)) % folds
    err_model, err_base = [], []
    for k in range(folds):
        tr, te = fold != k, fold == k
        coef = np.linalg.pinv(X[tr].T @ X[tr]) @ X[tr].T @ y[tr]
        err_model.extend(np.abs(np.exp(X[te] @ coef - y[te]) - 1))
        for i in np.where(te)[0]:
            same = tr & (area_idx == area_idx[i])
            base = np.median(y[same]) if same.any() else np.median(y[tr])
            err_base.append(abs(math.exp(base - y[i]) - 1))
    return float(np.median(err_model)), float(np.median(err_base))


def property_share(
    data: list[dict[str, Any]], resid: np.ndarray
) -> tuple[int, int, float] | None:
    """Share of the leftover spread that flats on the same property (same
    matrikkel kommune-gnr-bnr) have in common: (properties with 2+ flats,
    flats in them, share). None if fewer than 20 such properties."""
    groups: dict[str, list[float]] = {}
    for r, e in zip(data, resid):
        if r.get("property", "").count("-") == 2:
            groups.setdefault(r["property"], []).append(float(e))
    multi = [np.array(v) for v in groups.values() if len(v) > 1]
    if len(multi) < 20:
        return None
    n = sum(len(v) for v in multi)
    within = sum(((v - v.mean()) ** 2).sum() for v in multi) / (n - len(multi))
    total = np.concatenate(multi).var(ddof=1)
    return len(multi), n, float(max(0.0, 1 - within / total))


def pct(b: float) -> float:
    return math.exp(b) - 1


def format_report(
    data: list[dict[str, Any]], names: list[str], fit: Fit,
    cv: tuple[float, float], adjustments: dict[str, float], snapshot: str,
    same_property: tuple[int, int, float] | None = None,
) -> str:
    idx = {n: i for i, n in enumerate(names)}
    n = len(data)
    lines = [
        f"# Calibration from FINN.no asking prices ({snapshot})",
        "",
        f"{n} apartments, {len({r['area'] for r in data})} FINN areas. "
        f"R² = {fit.r2:.2f}.",
        "",
        "Effect = price per m² compared with an otherwise similar apartment in "
        "the same FINN area. 95% range in brackets. A range that crosses 0 "
        "means the data cannot tell the effect apart from zero.",
        "",
        "| Feature | Measured | 95% range | Share | Config now | Note |",
        "|---|---|---|---|---|---|",
    ]
    suggestions = []
    for name, label, key, note in active_features(data):
        i = idx[name]
        b, se = fit.coef[i], fit.se[i]
        lo, hi = pct(b - 1.96 * se), pct(b + 1.96 * se)
        share = sum(r[name] for r in data) / n
        sig = lo > 0 or hi < 0
        cfg = f"{adjustments[key]:+.0%}" if key and key in adjustments else "-"
        lines.append(
            f"| {label} | {pct(b):+.1%}{'' if sig else ' (n.s.)'} | "
            f"{lo:+.1%} … {hi:+.1%} | {share:.0%} | {cfg} | {note} |"
        )
        if key and (key in adjustments or key.startswith("road_noise")):
            suggestions.append((key, round(pct(b), 3), sig, note, round(share, 2)))

    b, se = fit.coef[idx["log_sqm"]], fit.se[idx["log_sqm"]]
    elasticity = -b
    lines += [
        "",
        f"Size: each doubling of m² changes price per m² by {pct(b * math.log(2)):+.1%}. "
        f"In config terms size_elasticity = {elasticity:.2f} "
        f"(95%: {elasticity - 1.96 * se:.2f} … {elasticity + 1.96 * se:.2f}); "
        f"config now {adjustments.get('size_elasticity', float('nan')):.2f}.",
        "",
        "## How much is left unexplained",
        "",
        f"Typical spread around the model: ±{pct(fit.resid_sd):.0%} "
        "(two apartments out of three fall within it).",
        f"Prediction test on apartments held out of the fit (5-fold): median error "
        f"{cv[0]:.1%}, against {cv[1]:.1%} when using only the area's median price/m².",
        "",
        *([
            f"Same property: on the {same_property[0]} properties with 2 or more flats "
            f"for sale ({same_property[1]} flats), {same_property[2]:.0%} of that spread "
            "is shared by the flats of one property: the building, its condition and "
            "its street count for about that much. This is the `same_property."
            "shared_share` value used by `evaluate --address` (an upper bound: flats of "
            "one new-build project are also priced together).",
            "",
        ] if same_property else []),
        "What remains is mostly what the data does not describe: the building "
        "itself, orientation and light, noise from trains, trams or the street "
        "side of the building, the view from that exact floor, "
        "condition and renovation, layout, and how the listing was priced.",
        "",
        "## Suggested config.yaml values",
        "",
        "Copy only those you agree with. (n.s.) = not distinguishable from zero: "
        "keeping 0 or the current value are both defensible.",
        "",
        "```yaml",
        "adjustments:",
    ]
    for key, val, sig, note, _ in suggestions:
        comment = "" if sig else "   # n.s."
        if note:
            comment += ("   # " if not comment else "; ") + note
        lines.append(f"  {key}: {val:+.3f}{comment}")
    lines += [f"  size_elasticity: {elasticity:.2f}", "  shares:"]
    lines += [f"    {key}: {share:.2f}" for key, *_, share in suggestions
              if key not in ("old_no_renovation", "renovated")]
    if same_property:
        lines += ["same_property:", f"  shared_share: {same_property[2]:.2f}"]
    lines += ["```", ""]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[1])
    p.add_argument("--listings", type=Path, default=LISTINGS_CSV)
    p.add_argument("--details", type=Path, default=DETAILS_CSV)
    p.add_argument("--config", type=Path, default=CONFIG_PATH)
    p.add_argument("--out", type=Path, default=REPORT_PATH)
    p.add_argument("--noise", type=Path, default=NOISE_CSV,
                   help="Road-noise lookups (scripts/fetch_noise.py); used if the file exists.")
    a = p.parse_args(argv)

    for path in (a.listings, a.details):
        if not path.exists():
            print(f"Missing {path}: run scripts/fetch_finn.py first.", file=sys.stderr)
            return 1
    listings = latest_rows(a.listings)
    noise = load_noise(a.noise)
    data = build_dataset(listings, load_details(a.details), noise)
    if noise is None:
        print("No road-noise file: calibrating without noise "
              "(run scripts/fetch_noise.py to add it).", file=sys.stderr)
    if len(data) < 200:
        print(f"Only {len(data)} usable apartments: too few to calibrate.", file=sys.stderr)
        return 1

    X, y, names = design_matrix(data)
    fit = fit_ols(X, y)
    areas = sorted({r["area"] for r in data})
    area_idx = np.array([areas.index(r["area"]) for r in data])
    cv = cross_validate(X, y, area_idx)
    with open(a.config, encoding="utf-8") as f:
        adjustments = yaml.safe_load(f)["adjustments"]

    report = format_report(data, names, fit, cv, adjustments, listings[0]["fetched_date"],
                           property_share(data, y - X @ fit.coef))
    print(report)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(report, encoding="utf-8")
    print(f"(saved to {a.out})")
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    sys.exit(main())

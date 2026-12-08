# -*- coding: utf-8 -*-
"""Tests for scripts/calibrate_finn.py, on synthetic data with known effects."""
from __future__ import annotations

import csv
import math
import random
import re

import numpy as np

from scripts import calibrate_finn as cal
from scripts.fetch_finn import DETAIL_FIELDS

LISTING_FIELDS = [
    "fetched_date", "finnkode", "finn_area", "bydel", "address", "asking_price",
    "total_price", "shared_cost_monthly", "sqm", "size_type", "price_per_sqm_total",
    "owner_type", "bedrooms", "elevator", "balcony", "lat", "lon",
]
TRUE = {"balcony": 0.04, "ground_floor": -0.05, "built_2015_plus": 0.20, "log_sqm": -0.25}
AREAS = {"Sagene - Torshov": 11.4, "Furuset": 10.9, "Sentrum": 11.6}


def _synthetic(n: int = 600, seed: int = 1, noise: float = 0.05):
    rng = random.Random(seed)
    listings, details = [], []
    for i in range(n):
        area = rng.choice(list(AREAS))
        sqm = rng.randint(30, 120)
        balcony = rng.random() < 0.6
        floor = rng.randint(1, 6)
        year = rng.choice([1930, 1975, 2018])
        logp = (AREAS[area] + TRUE["log_sqm"] * math.log(sqm / 60)
                + TRUE["balcony"] * balcony + TRUE["ground_floor"] * (floor <= 1)
                + TRUE["built_2015_plus"] * (year >= 2015) + rng.gauss(0, noise))
        code = str(100000 + i)
        listings.append({
            "fetched_date": "2026-02-01", "finnkode": code, "finn_area": area,
            "bydel": "x", "sqm": sqm, "price_per_sqm_total": round(math.exp(logp)),
            "elevator": "no", "balcony": "yes" if balcony else "no",
        })
        details.append({
            "finnkode": code, "floor": floor, "construction_year": year,
            "energy_label": "C", "ownership_type": "Selveier", "facilities": "",
        })
    # an older snapshot that must be ignored, and rows that must be filtered out
    listings.append({**listings[0], "fetched_date": "2026-01-01", "finnkode": "1"})
    listings.append({**listings[0], "finnkode": "2", "sqm": 5})           # too small
    details.append({**details[0], "finnkode": "2"})
    listings.append({**listings[0], "finnkode": "3"})                     # no year
    details.append({**details[0], "finnkode": "3", "construction_year": ""})
    listings.append({**listings[0], "finnkode": "4"})                     # no details
    return listings, details


def _write(path, fields, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fields})


def _files(tmp_path, n=600):
    listings, details = _synthetic(n)
    lp, dp = tmp_path / "listings.csv", tmp_path / "details.csv"
    _write(lp, LISTING_FIELDS, listings)
    _write(dp, DETAIL_FIELDS, details)
    return lp, dp


def test_build_dataset_filters_and_uses_latest_snapshot(tmp_path):
    lp, dp = _files(tmp_path)
    data = cal.build_dataset(cal.latest_rows(lp), cal.load_details(dp))
    codes = {r["finnkode"] for r in data}
    assert len(data) == 600
    assert not codes & {"1", "2", "3", "4"}


def test_build_dataset_flags():
    listings = [{"finnkode": "9", "finn_area": "A", "sqm": "50", "price_per_sqm_total": "90000",
                 "elevator": "no", "balcony": "no"}]
    details = {"9": {"floor": "7", "construction_year": "1950", "energy_label": "a ",
                     "ownership_type": "Andel ", "facilities": "Heis|Utsikt|Garasje/P-plass"}}
    r = cal.build_dataset(listings, details)[0]
    assert r["elevator"] == 1 and r["view"] == 1 and r["parking"] == 1
    assert r["high_floor"] == 1 and r["ground_floor"] == 0
    assert r["built_pre_1960"] == 1 and r["energy_ab"] == 1 and r["coop"] == 1
    assert r["balcony"] == 0 and r["quiet"] == 0


def test_regression_recovers_known_effects(tmp_path):
    lp, dp = _files(tmp_path)
    data = cal.build_dataset(cal.latest_rows(lp), cal.load_details(dp))
    X, y, names = cal.design_matrix(data)
    fit = cal.fit_ols(X, y)
    idx = {n: i for i, n in enumerate(names)}
    for name, true in TRUE.items():
        assert abs(fit.coef[idx[name]] - true) < 0.02, name
        assert fit.se[idx[name]] > 0
    assert fit.r2 > 0.8
    assert abs(fit.resid_sd - 0.05) < 0.01


def test_cross_validation_beats_area_median(tmp_path):
    lp, dp = _files(tmp_path)
    data = cal.build_dataset(cal.latest_rows(lp), cal.load_details(dp))
    X, y, _ = cal.design_matrix(data)
    areas = sorted({r["area"] for r in data})
    area_idx = np.array([areas.index(r["area"]) for r in data])
    model, base = cal.cross_validate(X, y, area_idx)
    assert model < base
    assert model < 0.06


def test_main_writes_report(tmp_path, capsys):
    lp, dp = _files(tmp_path)
    out = tmp_path / "report.md"
    assert cal.main(["--listings", str(lp), "--details", str(dp), "--out", str(out),
                     "--noise", str(tmp_path / "no_noise.csv")]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| Balcony / terrace |" in text and "```yaml" in text
    balcony = float(re.search(r"^  balcony: ([+-][\d.]+)", text, re.M).group(1))
    assert abs(balcony - (math.exp(TRUE["balcony"]) - 1)) < 0.02
    elasticity = float(re.search(r"^  size_elasticity: ([\d.]+)", text, re.M).group(1))
    assert abs(elasticity - 0.25) < 0.03
    assert text in capsys.readouterr().out


def test_main_refuses_too_little_data(tmp_path, capsys):
    lp, dp = _files(tmp_path, n=50)
    assert cal.main(["--listings", str(lp), "--details", str(dp),
                     "--out", str(tmp_path / "r.md"),
                     "--noise", str(tmp_path / "no_noise.csv")]) == 1
    assert "too few" in capsys.readouterr().err


def test_main_missing_files(tmp_path, capsys):
    assert cal.main(["--listings", str(tmp_path / "nope.csv"),
                     "--details", str(tmp_path / "nope2.csv")]) == 1
    assert "fetch_finn.py" in capsys.readouterr().err


def _with_noise(tmp_path, n=600, effect=-0.06, seed=2):
    """Synthetic data plus a noise file: apartments at >= 65 dB are priced
    `effect` (log points) lower; one apartment has no noise lookup."""
    listings, details = _synthetic(n)
    rng = random.Random(seed)
    noise_rows = []
    for i, r in enumerate(listings):
        r["lat"], r["lon"] = f"{59.9 + i / 1e4:.4f}", "10.7500"
        if r["finnkode"] == listings[1]["finnkode"]:
            continue                                  # no lookup -> left out
        lden = rng.choice([0, 0, 55, 60, 65, 70])
        if lden >= 65:
            r["price_per_sqm_total"] = round(int(r["price_per_sqm_total"]) * math.exp(effect))
        noise_rows.append({"lat": r["lat"], "lon": r["lon"], "lden_db": lden,
                           "fetched_date": "2026-02-02"})
    lp, dp, npath = tmp_path / "l.csv", tmp_path / "d.csv", tmp_path / "noise.csv"
    _write(lp, LISTING_FIELDS, listings)
    _write(dp, DETAIL_FIELDS, details)
    _write(npath, ["lat", "lon", "lden_db", "fetched_date"], noise_rows)
    return lp, dp, npath, listings[1]["finnkode"]


def test_noise_features_measured(tmp_path):
    lp, dp, npath, skipped = _with_noise(tmp_path)
    noise = cal.load_noise(npath)
    data = cal.build_dataset(cal.latest_rows(lp), cal.load_details(dp), noise)
    assert skipped not in {r["finnkode"] for r in data}
    assert {r["noise_55"] + r["noise_65"] for r in data} == {0, 1}
    X, y, names = cal.design_matrix(data)
    fit = cal.fit_ols(X, y)
    assert abs(fit.coef[names.index("noise_65")] - (-0.06)) < 0.02
    assert abs(fit.coef[names.index("noise_55")]) < 0.02


def test_main_reports_noise_when_file_exists(tmp_path):
    lp, dp, npath, _ = _with_noise(tmp_path)
    out = tmp_path / "report.md"
    assert cal.main(["--listings", str(lp), "--details", str(dp), "--out", str(out),
                     "--noise", str(npath)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "| Road noise 65 dB or more |" in text
    assert re.search(r"^  road_noise_65: -0\.0[4-8]", text, re.M)


def test_no_noise_file_means_no_noise_features(tmp_path):
    assert cal.load_noise(tmp_path / "missing.csv") is None
    lp, dp = _files(tmp_path)
    data = cal.build_dataset(cal.latest_rows(lp), cal.load_details(dp))
    assert "noise_65" not in data[0]
    assert cal.active_features(data) == cal.FEATURES


def test_property_share_measures_building_effect():
    rng = np.random.default_rng(0)
    data, resid = [], []
    for p in range(100):
        building = rng.normal(0, 0.1)
        for _ in range(3):
            data.append({"property": f"301-{p}-1"})
            resid.append(building + rng.normal(0, 0.1))     # half shared, half own
    data.append({"property": ""}); resid.append(5.0)       # no ID: ignored
    n_props, n_flats, share = cal.property_share(data, np.array(resid))
    assert (n_props, n_flats) == (100, 300)
    assert 0.35 < share < 0.65
    assert cal.property_share(data[:30], np.array(resid[:30])) is None

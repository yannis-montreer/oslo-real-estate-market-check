# -*- coding: utf-8 -*-
"""
Looks up the road-noise level at each FINN.no apartment, from Statens
vegvesen's public strategic noise map (open data, NLOD licence).

The map gives Lden (day-evening-night average, in dB) in 5 dB bands:
55, 60, 65, 70, 75 (= "at least that many dB"). Below 55 dB a point is
outside every band and is stored as 0. It covers roads only (all main roads,
and in Oslo also municipal roads with more than 500 vehicles a day), not
trains, trams or aircraft. It is computed at ground level around the
building: one value per address, not per floor or per side of the building.

One request per distinct coordinate, with a pause between requests, and
each answer is kept in data/finn_noise.csv: later runs only look up new
apartments.

Usage:
    python scripts/fetch_noise.py [--limit 20]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import sys
import time
from pathlib import Path
from typing import Any, Callable

import requests
import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LISTINGS_CSV = PROJECT_ROOT / "data" / "finn_listings.csv"
NOISE_CSV = PROJECT_ROOT / "data" / "finn_noise.csv"
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
FIELDS = ["lat", "lon", "lden_db", "fetched_date"]


def key(lat: Any, lon: Any) -> tuple[str, str] | None:
    """Coordinates as stored by fetch_finn.py (4 decimals, ~10 m)."""
    try:
        return f"{float(lat):.4f}", f"{float(lon):.4f}"
    except (TypeError, ValueError):
        return None


def load_noise(path: Path) -> dict[tuple[str, str], int]:
    if not path.exists():
        return {}
    with open(path, newline="", encoding="utf-8") as f:
        out = {}
        for r in csv.DictReader(f):
            k = key(r["lat"], r["lon"])
            if k and r["lden_db"] != "":
                out[k] = int(r["lden_db"])
        return out


def feature_info_params(cfg: dict[str, Any], lat: float, lon: float) -> dict[str, Any]:
    """WMS 1.3.0 GetFeatureInfo for one point. EPSG:4326 in WMS 1.3.0 is
    lat,lon order. The box is ~110 m wide; the point is the centre pixel."""
    d = 0.0005
    return {
        "service": "WMS", "version": "1.3.0", "request": "GetFeatureInfo",
        "layers": cfg["layer"], "query_layers": cfg["layer"], "crs": "EPSG:4326",
        "bbox": f"{lat - d},{lon - 2 * d},{lat + d},{lon + 2 * d}",
        "width": 101, "height": 101, "i": 50, "j": 50,
        "info_format": "application/json", "feature_count": 10,
    }


def lden_from_response(doc: dict[str, Any]) -> int:
    """Highest band among the zones the point falls in; 0 = below 55 dB."""
    levels = []
    for f in doc.get("features") or []:
        props = f.get("properties") or {}
        if str(props.get("STØYENHET", "")).upper() not in ("", "LDEN"):
            continue
        try:
            levels.append(int(float(props["STØYINTERVALL"])))
        except (KeyError, TypeError, ValueError):
            continue
    return max(levels, default=0)


def coordinates_to_look_up(
    listings_csv: Path, known: dict[tuple[str, str], int]
) -> list[tuple[str, str]]:
    with open(listings_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    todo, seen = [], set(known)
    for r in rows:
        k = key(r.get("lat"), r.get("lon"))
        if k and k not in seen:
            seen.add(k)
            todo.append(k)
    return todo


def append_row(path: Path, row: dict[str, Any]) -> None:
    new = not path.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new:
            w.writeheader()
        w.writerow(row)


def run(
    cfg: dict[str, Any], listings_csv: Path, noise_csv: Path, limit: int | None,
    get: Callable[..., Any], sleep: Callable[[float], None] = time.sleep,
) -> tuple[int, int]:
    """Returns (looked up, failed)."""
    todo = coordinates_to_look_up(listings_csv, load_noise(noise_csv))
    if limit is not None:
        todo = todo[:limit]
    print(f"{len(todo)} new coordinates to look up.")
    today = dt.date.today().isoformat()
    delay = float(cfg.get("request_delay_seconds", 1.0))
    max_fail = int(cfg.get("max_consecutive_failures", 5))
    done = failed = streak = 0
    for n, (lat, lon) in enumerate(todo, 1):
        if n > 1:
            sleep(delay)
        try:
            resp = get(cfg["wms_url"], params=feature_info_params(cfg, float(lat), float(lon)),
                       headers={"User-Agent": cfg["user_agent"]}, timeout=30)
            resp.raise_for_status()
            lden = lden_from_response(resp.json())
        except (requests.RequestException, ValueError) as exc:
            failed += 1
            streak += 1
            print(f"  {lat},{lon}: failed ({exc})", file=sys.stderr)
            if streak >= max_fail:
                print(f"{streak} failures in a row — stopping.", file=sys.stderr)
                break
            continue
        streak = 0
        append_row(noise_csv, {"lat": lat, "lon": lon, "lden_db": lden, "fetched_date": today})
        done += 1
        if n % 100 == 0:
            print(f"  {n}/{len(todo)}")
    print(f"Done: {done} looked up, {failed} failed. Saved in {noise_csv}.")
    return done, failed


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Road-noise level at each FINN apartment.")
    p.add_argument("--listings", type=Path, default=LISTINGS_CSV)
    p.add_argument("--out", type=Path, default=NOISE_CSV)
    p.add_argument("--config", type=Path, default=CONFIG_PATH)
    p.add_argument("--limit", type=int, default=None, help="Look up at most this many.")
    a = p.parse_args(argv)
    if not a.listings.exists():
        print(f"Missing {a.listings}: run scripts/fetch_finn.py first.", file=sys.stderr)
        return 1
    with open(a.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)["sources"]["road_noise"]
    with requests.Session() as s:
        done, failed = run(cfg, a.listings, a.out, a.limit, s.get)
    return 0 if failed == 0 or done > 0 else 1


if __name__ == "__main__":
    sys.exit(main())

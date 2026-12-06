# -*- coding: utf-8 -*-
"""
Takes a snapshot of the Oslo apartments currently for sale on FINN.no and
stores it in data/finn_listings.csv (git-ignored, never committed).

PERMISSION. FINN.no's robots.txt and terms prohibit automated collection
without their explicit written consent. This script is meant to be used only
by someone who has that consent. The project owner has it for personal,
non-commercial use, with the data stored locally, not republished, and at
low request frequency. Keep your own copy of FINN's reply (for example in
data/finn_permission.txt, which is git-ignored).

What it does:
  1. For each of FINN's Oslo search areas (config.yaml, sources.finn.areas),
     reads the apartment search result pages, one page at a time, with a
     pause between every request (request_delay_seconds).
  2. Reads the listings from the data the page already embeds for its own
     front end (React Router "turbo-stream" payload), not from HTML layout.
  3. Keeps only public listing facts: price, size, area, owner type,
     elevator/balcony, coordinates. No seller or agent contact details.
  4. Writes the snapshot under today's date. Earlier snapshots are kept, so
     asking-price trends can be followed over time; re-running on the same
     day replaces that day's snapshot.

Run by hand or from a scheduled task, at most about once a week:
    python scripts/fetch_finn.py
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.data_access import load_config  # noqa: E402
from scripts.fetch_data import make_robot_parser, update_meta  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
FINN_CSV = DATA_DIR / "finn_listings.csv"

FIELDS = [
    "fetched_date", "finnkode", "finn_area", "bydel", "address",
    "asking_price", "total_price", "shared_cost_monthly", "sqm", "size_type",
    "price_per_sqm_total", "owner_type", "bedrooms", "elevator", "balcony",
    "lat", "lon",
]


class FinnShapeError(Exception):
    """The page was fetched but no longer has the structure this script reads."""


# --------------------------------------------------------------------------
# Decoding the page's embedded data
# --------------------------------------------------------------------------

_ENQUEUE_RE = re.compile(r'streamController\.enqueue\((".*?")\);?</script>', re.S)
# Negative indices are special values in the turbo-stream format.
_SPECIAL = {-1: None, -2: None, -3: None, -4: None, -5: None, -6: 0.0, -7: None}


def decode_turbo_stream(arr: list[Any]) -> Any:
    """Rebuild the object graph from React Router's flat turbo-stream array:
    objects are {"_<key index>": <value index>}, lists hold value indices."""
    memo: dict[int, Any] = {}

    def hydrate(i: Any) -> Any:
        if not isinstance(i, int):
            return i
        if i < 0:
            return _SPECIAL.get(i)
        if i in memo:
            return memo[i]
        v = arr[i]
        if isinstance(v, dict):
            out: dict[str, Any] = {}
            memo[i] = out
            for k, val in v.items():
                out[str(arr[int(k[1:])])] = hydrate(val)
            return out
        if isinstance(v, list):
            if v and isinstance(v[0], str) and len(v[0]) == 1:  # typed value (Date, Map...)
                memo[i] = None
                return None
            out_l: list[Any] = []
            memo[i] = out_l
            out_l.extend(hydrate(x) for x in v)
            return out_l
        memo[i] = v
        return v

    return hydrate(0)


def _find_key(obj: Any, key: str) -> Any:
    stack = [obj]
    seen: set[int] = set()
    while stack:
        o = stack.pop()
        if id(o) in seen:
            continue
        seen.add(id(o))
        if isinstance(o, dict):
            if key in o:
                return o[key]
            stack.extend(o.values())
        elif isinstance(o, list):
            stack.extend(o)
    return None


def extract_results(html: str) -> tuple[list[dict[str, Any]], int]:
    """Return (listings, last_page) from a FINN search result page."""
    for raw in _ENQUEUE_RE.findall(html):
        if "docs" not in raw:
            continue
        root = decode_turbo_stream(json.loads(json.loads(raw)))
        results = _find_key(root, "results")
        if isinstance(results, dict) and isinstance(results.get("docs"), list):
            paging = (results.get("metadata") or {}).get("paging") or {}
            return results["docs"], int(paging.get("last") or 1)
    raise FinnShapeError("no search results found in the page's embedded data")


# --------------------------------------------------------------------------
# Listing -> CSV row
# --------------------------------------------------------------------------

def _amount(doc: dict[str, Any], key: str) -> int | None:
    v = doc.get(key)
    if isinstance(v, dict) and isinstance(v.get("amount"), (int, float)):
        return int(v["amount"])
    return None


def listing_to_row(
    doc: dict[str, Any], finn_area: str, bydel: str | None, fetched: str
) -> dict[str, Any] | None:
    """One CSV row, or None for listings that can't be compared per m²
    (new-build projects with a range of units, missing price or size)."""
    if doc.get("type") != "realestate":
        return None
    area = doc.get("area_range") or {}
    sqm = area.get("size_from")
    if not sqm or area.get("size_to") not in (None, sqm):
        return None
    asking = _amount(doc, "price_suggestion")
    total = _amount(doc, "price_total") or asking
    if not asking or not total:
        return None
    features = set(doc.get("features") or [])
    coords = doc.get("coordinates") or {}
    return {
        "fetched_date": fetched,
        "finnkode": str(doc.get("id") or doc.get("ad_id")),
        "finn_area": finn_area,
        "bydel": bydel or "",
        "address": doc.get("location") or "",
        "asking_price": asking,
        "total_price": total,
        "shared_cost_monthly": _amount(doc, "price_shared_cost") or "",
        "sqm": sqm,
        "size_type": area.get("description") or "",
        "price_per_sqm_total": round(total / sqm),
        "owner_type": (doc.get("owner_type_description") or "").strip(),
        "bedrooms": doc.get("number_of_bedrooms") if doc.get("number_of_bedrooms") is not None else "",
        "elevator": "yes" if "has_elevator" in features else "no",
        "balcony": "yes" if "has_balcony" in features else "no",
        "lat": coords.get("lat", ""),
        "lon": coords.get("lon", ""),
    }


def write_snapshot(csv_path: Path, rows: list[dict[str, Any]], fetched: str) -> int:
    """Replace today's snapshot, keep earlier ones. Returns the total row count."""
    kept: list[dict[str, Any]] = []
    if csv_path.exists():
        with open(csv_path, newline="", encoding="utf-8") as f:
            kept = [r for r in csv.DictReader(f) if r["fetched_date"] != fetched]
    all_rows = kept + rows
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(all_rows)
    return len(all_rows)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Snapshot of Oslo apartments for sale on FINN.no -> data/finn_listings.csv. "
        "Requires FINN.no's written permission (see README)."
    )
    parser.add_argument("--only", default=None, help="Only this FINN area (e.g. 'Bjerke'), for quick tests.")
    parser.add_argument("--dry-run", action="store_true", help="Fetch and summarise, write nothing.")
    args = parser.parse_args(argv)

    cfg = load_config(PROJECT_ROOT / "config.yaml")["sources"]["finn"]
    ua = cfg["user_agent"]
    delay = float(cfg.get("request_delay_seconds", 4.0))
    max_pages = int(cfg.get("max_pages_per_area", 40))

    try:
        rp = make_robot_parser(cfg["robots_txt"])
    except Exception as exc:
        print(f"Could not read robots.txt ({exc}) — stopping.", file=sys.stderr)
        return 1

    areas = cfg["areas"]
    if args.only:
        areas = {k: v for k, v in areas.items() if v["finn_name"].lower() == args.only.lower()}
        if not areas:
            print(f"FINN area not found in config.yaml: {args.only!r}", file=sys.stderr)
            return 1

    fetched = date.today().isoformat()
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    failures: list[str] = []
    session = requests.Session()
    session.headers["User-Agent"] = ua

    for code, area in areas.items():
        name, bydel = area["finn_name"], area.get("bydel")
        page, last, n_area = 1, 1, 0
        try:
            while page <= min(last, max_pages):
                url = f"{cfg['search_url']}?location={code}&property_type={cfg['property_type']}&page={page}"
                if not rp.can_fetch(ua, url):
                    raise FinnShapeError(f"robots.txt disallows {url}")
                resp = session.get(url, timeout=20)
                resp.raise_for_status()
                docs, last = extract_results(resp.text)
                for doc in docs:
                    row = listing_to_row(doc, name, bydel, fetched)
                    if row and row["finnkode"] not in seen:
                        seen.add(row["finnkode"])
                        rows.append(row)
                        n_area += 1
                page += 1
                time.sleep(delay)
        except (requests.RequestException, FinnShapeError, ValueError) as exc:
            print(f"Failed on '{name}' page {page}: {exc}", file=sys.stderr)
            failures.append(name)
            time.sleep(delay)
            continue
        print(f"OK  {name}: {n_area} listings ({page - 1} pages).")

    if not rows:
        print("No listings fetched — existing file left unchanged.", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"\n[dry-run] {len(rows)} listings fetched, nothing written.")
    else:
        total = write_snapshot(FINN_CSV, rows, fetched)
        print(f"\ndata/finn_listings.csv updated: {len(rows)} listings today, {total} rows in total.")
        update_meta(
            DATA_DIR / "bydel_prices_meta.json", "finn",
            url=cfg["search_url"], listings=len(rows), failed_areas=failures,
        )

    if failures:
        print(f"\nFailed areas: {', '.join(failures)}.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    sys.exit(main())

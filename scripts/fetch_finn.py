# -*- coding: utf-8 -*-
"""
Takes a snapshot of the Oslo apartments currently for sale on FINN.no
(data/finn_listings.csv), then fetches the full public details of every
listing not seen before (data/finn_details.csv). Both files are git-ignored
and never committed.

PERMISSION. FINN.no's robots.txt and terms prohibit automated collection
without their explicit written consent. This script is meant to be used only
by someone who has that consent. The project owner has it for personal,
non-commercial use, with the data stored locally, not republished, and at
low request frequency. Keep your own copy of FINN's reply (for example in
data/finn_permission.txt, which is git-ignored).

What it does:
  1. For each of FINN's Oslo search areas (config.yaml, sources.finn.areas),
     reads the apartment search result pages, one page at a time.
  2. Reads the listings from the data the page already embeds for its own
     front end (React Router "turbo-stream" payload), not from HTML layout.
  3. Writes the snapshot under today's date. Earlier snapshots are kept, so
     asking-price trends can be followed over time; re-running on the same
     day replaces that day's snapshot.
  4. Opens the page of each listing that has no details yet and stores its
     facts: floor, year built, area measures, rooms, energy label, shared
     debt, tax value, plot, facilities, property ID (gnr/bnr). Details are
     saved one listing at a time, so an interrupted run resumes where it
     stopped. Floor or year built don't change, so later runs only fetch
     new listings (--refresh-details refetches all).

Only public listing facts are kept: no seller or agent contact details, no
descriptions or images. Before every request the script pauses for a
duration picked at random from 3.0, 3.1 ... 5.0 seconds (config.yaml).

Run by hand or from the weekly scheduled task:
    python scripts/fetch_finn.py
"""
from __future__ import annotations

import argparse
import csv
import json
import random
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
DETAILS_CSV = DATA_DIR / "finn_details.csv"

FIELDS = [
    "fetched_date", "finnkode", "finn_area", "bydel", "address",
    "asking_price", "total_price", "shared_cost_monthly", "sqm", "size_type",
    "price_per_sqm_total", "owner_type", "bedrooms", "elevator", "balcony",
    "lat", "lon",
]


DETAIL_FIELDS = [
    "finnkode", "details_fetched_date", "title", "property_type", "ownership_type",
    "floor", "construction_year", "rooms", "bedrooms",
    "bra_total", "bra_i", "bra_e", "open_area", "plot_area", "plot_owned",
    "energy_label", "asking_price", "total_price", "collective_debt",
    "collective_assets", "sales_cost_sum", "tax_value", "shared_cost_monthly",
    "facilities", "cadastre", "disposed", "last_edited",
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


def detail_row(html: str, finnkode: str, fetched: str) -> dict[str, Any]:
    """Public facts of one listing page. Contact details, descriptions,
    images and links are deliberately not read."""
    ad = meta = None
    for raw in _ENQUEUE_RE.findall(html):
        if "objectData" not in raw:
            continue
        obj = _find_key(decode_turbo_stream(json.loads(json.loads(raw))), "objectData")
        if isinstance(obj, dict) and isinstance(obj.get("ad"), dict):
            ad, meta = obj["ad"], obj.get("meta") or {}
            break
    if ad is None:
        raise FinnShapeError("no listing data found in the page")

    size = ad.get("size") or {}
    price = ad.get("price") or {}
    plot = ad.get("plot") or {}
    disposed = meta.get("disposed") if isinstance(meta.get("disposed"), dict) else {}
    cad = (ad.get("cadastres") or [{}])[0] or {}
    cadastre = "-".join(
        str(cad[k]) for k in ("municipalityNumber", "landNumber", "titleNumber", "sectionNumber")
        if cad.get(k) is not None
    )

    def v(x: Any) -> Any:
        if isinstance(x, str):
            return x.strip()
        return "" if x is None else x

    return {
        "finnkode": finnkode,
        "details_fetched_date": fetched,
        "title": v(ad.get("title")),
        "property_type": v(ad.get("propertyType")),
        "ownership_type": v(ad.get("ownershipType")),
        "floor": v(ad.get("floor")),
        "construction_year": v(ad.get("constructionYear")),
        "rooms": v(ad.get("rooms")),
        "bedrooms": v(ad.get("bedrooms")),
        "bra_total": v(size.get("usable")),
        "bra_i": v(size.get("usableAreaI")),
        "bra_e": v(size.get("usableAreaE")),
        "open_area": v(size.get("openArea")),
        "plot_area": v(plot.get("area")),
        "plot_owned": "" if plot.get("owned") is None else ("yes" if plot["owned"] else "no"),
        "energy_label": v((ad.get("energyLabel") or {}).get("class")),
        "asking_price": v(price.get("suggestion")),
        "total_price": v(price.get("total")),
        "collective_debt": v(price.get("collectiveDebt")),
        "collective_assets": v(price.get("collectiveAssets")),
        "sales_cost_sum": v(price.get("salesCostSum")),
        "tax_value": v(price.get("taxValue")),
        "shared_cost_monthly": v((ad.get("sharedCost") or {}).get("amount")),
        "facilities": "|".join(ad.get("facilities") or []),
        "cadastre": cadastre,
        "disposed": "yes" if disposed.get("value") or ad.get("disposed") else "no",
        "last_edited": v(meta.get("edited")),
    }


def known_detail_codes(csv_path: Path) -> set[str]:
    if not csv_path.exists():
        return set()
    with open(csv_path, newline="", encoding="utf-8") as f:
        return {r["finnkode"] for r in csv.DictReader(f)}


def append_detail(csv_path: Path, row: dict[str, Any]) -> None:
    """Append one row (or replace the listing's previous row on refresh)."""
    rows: list[dict[str, Any]] = []
    if csv_path.exists():
        with open(csv_path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    if any(r["finnkode"] == row["finnkode"] for r in rows):
        rows = [r for r in rows if r["finnkode"] != row["finnkode"]] + [row]
        mode = "w"
    else:
        rows, mode = [row], "a"
    new_file = mode == "w" or not csv_path.exists()
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, mode, newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
        if new_file:
            w.writeheader()
        w.writerows(rows)


def make_pause(cfg: dict[str, Any], rng: random.Random | None = None):
    """Return pause(): sleeps a duration picked at random from
    min, min+step ... max (3.0, 3.1 ... 5.0 s by default)."""
    lo = float(cfg.get("delay_min_seconds", 3.0))
    hi = float(cfg.get("delay_max_seconds", 5.0))
    step = float(cfg.get("delay_step_seconds", 0.1))
    choices = [round(lo + i * step, 3) for i in range(int(round((hi - lo) / step)) + 1)]
    rng = rng or random.Random()

    def pause(sleep=time.sleep) -> float:
        d = rng.choice(choices)
        sleep(d)
        return d

    pause.choices = choices  # type: ignore[attr-defined]
    return pause


def write_snapshot(
    csv_path: Path, rows: list[dict[str, Any]], fetched: str, areas: set[str] | None = None
) -> int:
    """Replace today's snapshot (only the given FINN areas' rows if `areas`
    is set, e.g. with --only), keep everything else. Returns the row count."""
    kept: list[dict[str, Any]] = []
    if csv_path.exists():
        with open(csv_path, newline="", encoding="utf-8") as f:
            kept = [
                r for r in csv.DictReader(f)
                if r["fetched_date"] != fetched or (areas is not None and r["finn_area"] not in areas)
            ]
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
        description="Snapshot of Oslo apartments for sale on FINN.no -> data/finn_listings.csv, "
        "plus listing details -> data/finn_details.csv. Requires FINN.no's written permission (see README)."
    )
    parser.add_argument("--only", default=None, help="Only this FINN area (e.g. 'Bjerke'), for quick tests.")
    parser.add_argument("--dry-run", action="store_true", help="Search pages only, write nothing.")
    parser.add_argument("--no-details", action="store_true", help="Skip the listing pages.")
    parser.add_argument("--refresh-details", action="store_true",
                        help="Refetch details for every listing in today's snapshot, not just new ones.")
    parser.add_argument("--max-details", type=int, default=None, help="Fetch at most N listing pages (tests).")
    args = parser.parse_args(argv)

    cfg = load_config(PROJECT_ROOT / "config.yaml")["sources"]["finn"]
    ua = cfg["user_agent"]
    pause = make_pause(cfg)
    max_pages = int(cfg.get("max_pages_per_area", 40))
    max_fail = int(cfg.get("max_consecutive_failures", 10))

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

    def get(url: str) -> requests.Response:
        if not rp.can_fetch(ua, url):
            raise FinnShapeError(f"robots.txt disallows {url}")
        pause()
        return session.get(url, timeout=20)

    # 1. Search pages -> snapshot
    for code, area in areas.items():
        name, bydel = area["finn_name"], area.get("bydel")
        page, last, n_area = 1, 1, 0
        try:
            while page <= min(last, max_pages):
                resp = get(f"{cfg['search_url']}?location={code}&property_type={cfg['property_type']}&page={page}")
                resp.raise_for_status()
                docs, last = extract_results(resp.text)
                for doc in docs:
                    row = listing_to_row(doc, name, bydel, fetched)
                    if row and row["finnkode"] not in seen:
                        seen.add(row["finnkode"])
                        rows.append(row)
                        n_area += 1
                page += 1
        except (requests.RequestException, FinnShapeError, ValueError) as exc:
            print(f"Failed on '{name}' page {page}: {exc}", file=sys.stderr)
            failures.append(name)
            continue
        print(f"OK  {name}: {n_area} listings ({page - 1} pages).", flush=True)

    if not rows:
        print("No listings fetched — existing files left unchanged.", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"\n[dry-run] {len(rows)} listings fetched, nothing written.")
        return 2 if failures else 0

    only_areas = {a["finn_name"] for a in areas.values()} if args.only else None
    total = write_snapshot(FINN_CSV, rows, fetched, only_areas)
    print(f"\ndata/finn_listings.csv updated: {len(rows)} listings today, {total} rows in total.", flush=True)

    # 2. Listing pages -> details (new listings only, unless --refresh-details)
    n_details = n_detail_fail = 0
    stopped = False
    if not args.no_details:
        known = set() if args.refresh_details else known_detail_codes(DETAILS_CSV)
        todo = [r["finnkode"] for r in rows if r["finnkode"] not in known]
        if args.max_details is not None:
            todo = todo[: args.max_details]
        print(f"Fetching details for {len(todo)} listings (~{len(todo) * 4 / 60:.0f} min)...", flush=True)
        consecutive = 0
        for n, code in enumerate(todo, 1):
            try:
                resp = get(f"{cfg['ad_url']}?finnkode={code}")
                if resp.status_code in (404, 410):  # removed since the search
                    continue
                resp.raise_for_status()
                append_detail(DETAILS_CSV, detail_row(resp.text, code, fetched))
                n_details += 1
                consecutive = 0
            except (requests.RequestException, FinnShapeError, ValueError) as exc:
                n_detail_fail += 1
                consecutive += 1
                print(f"  details failed for {code}: {exc}", file=sys.stderr)
                if consecutive >= max_fail:
                    print(f"{consecutive} failures in a row — stopping politely; "
                          f"the next run resumes from here.", file=sys.stderr)
                    stopped = True
                    break
            if n % 100 == 0:
                print(f"  {n}/{len(todo)} listing pages done", flush=True)
        print(f"data/finn_details.csv: {n_details} listings added, {n_detail_fail} failed.")

    update_meta(
        DATA_DIR / "bydel_prices_meta.json", "finn",
        url=cfg["search_url"], listings=len(rows), failed_areas=failures,
        details_added=n_details, details_failed=n_detail_fail,
    )

    if failures or stopped:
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

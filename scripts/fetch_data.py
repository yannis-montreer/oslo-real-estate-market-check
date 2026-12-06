# -*- coding: utf-8 -*-
"""
Refreshes data/bydel_prices.csv (Nordvikbolig) and data/ssb_oslo_index.csv (SSB).

RUN BY HAND, at most once a month — no cron, no loop, no polling. See
README.md, "Updating the data".

Legal constraints respected (see spec):
  - Only pages of already-aggregated, public statistics that their
    publishers chose to publish (no individual listings, no individual
    transaction records).
  - robots.txt checked programmatically before every request.
  - Identifiable User-Agent.
  - One request per target page, with a pause between each (no aggressive
    loop); the whole script is meant to run only once a month.
  - No requests to the national classifieds site (explicit anti-scraping
    terms of service) or to any paywalled valuation site. The list of
    forbidden sources by name is documented in README.md rather than
    repeated here, so their names don't end up scattered across code files.
    Krogsveen is NOT scraped automatically — manual cross-check only,
    documented in README.md ("Data sources").

Everything this script writes goes to data/, which is git-ignored: the
downloaded data stays on your computer and is never committed.

What this script actually does:
  1. Fetches the Nordvikbolig page for each bydel + the Oslo-wide page
     (used as a fallback for "Sentrum", which the source does not break out
     individually — see config.yaml).
  2. Extracts the price series from the JSON the site already embeds in
     <script id="__NEXT_DATA__"> (server-rendered Apollo/GraphQL payload).
     This is sturdier than parsing an HTML table or an SVG/canvas chart: the
     data is structured, no need to guess a fragile CSS selector. If
     Nordvikbolig changes its front-end framework, this tag will disappear
     and the script will fail CLEANLY (see DataShapeError below), not
     silently.
  3. Upserts into data/bydel_prices.csv (merge on the (bydel, year_month)
     key; existing history is kept even if the site's sliding window ever
     shortens the period it covers).
  4. Fetches the SSB index (table 07221) on a best-effort basis; an SSB
     failure does not block the Nordvikbolig update (SSB is only an
     indicative macro benchmark, not essential data).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any
from urllib import robotparser

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts.data_access import LEGACY_PRICE_COLUMN, PRICE_COLUMN, load_config  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"


class DataShapeError(Exception):
    """The page was fetched but its structure no longer matches what this
    script knows how to parse (site switched framework, renamed a field, etc.)."""


# --------------------------------------------------------------------------
# robots.txt
# --------------------------------------------------------------------------

def make_robot_parser(robots_url: str) -> robotparser.RobotFileParser:
    rp = robotparser.RobotFileParser()
    rp.set_url(robots_url)
    rp.read()
    return rp


# --------------------------------------------------------------------------
# Nordvikbolig
# --------------------------------------------------------------------------

def fetch_bydel_page(page_url: str, user_agent: str, timeout: float = 15.0) -> str:
    resp = requests.get(page_url, headers={"User-Agent": user_agent}, timeout=timeout)
    resp.raise_for_status()
    return resp.text


def extract_price_series(html: str) -> list[dict[str, Any]]:
    """Parse the __NEXT_DATA__ tag and return [{"year_month", "price"}, ...].

    Expected structure (observed on 2026-08-19):
      props.apolloState.ROOT_QUERY["priceStatistics({...})"].indexes
      -> list of {"dato": "YYYY-MM-DDT...", "snittKvmPris": float, ...}
    """
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None or not script.string:
        raise DataShapeError(
            "<script id='__NEXT_DATA__'> tag not found — the page structure "
            "has probably changed."
        )
    try:
        payload = json.loads(script.string)
        root_query = payload["props"]["apolloState"]["ROOT_QUERY"]
        key = next(k for k in root_query if k.startswith("priceStatistics("))
        indexes = root_query[key]["indexes"]
        if not isinstance(indexes, list):
            raise DataShapeError("Unexpected 'indexes' field (not a list).")
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise DataShapeError(f"Unexpected JSON structure in __NEXT_DATA__: {exc}") from exc
    except StopIteration as exc:
        raise DataShapeError("'priceStatistics(...)' field not found in ROOT_QUERY.") from exc

    rows = []
    for entry in indexes:
        try:
            rows.append({"year_month": entry["dato"][:7], "price": round(entry["snittKvmPris"])})
        except (KeyError, TypeError) as exc:
            raise DataShapeError(f"Malformed 'indexes' entry: {entry!r} ({exc})") from exc
    return rows


# --------------------------------------------------------------------------
# CSV upsert
# --------------------------------------------------------------------------

def upsert_csv_rows(csv_path: Path, new_rows: list[tuple[str, str, int, str]]) -> int:
    """Merge new_rows = [(bydel, year_month, price, source), ...] into the
    existing CSV, keyed on (bydel, year_month), and rewrite it sorted.
    Returns the total number of rows after the merge."""
    existing: dict[tuple[str, str], tuple[str, str, str, str]] = {}
    if csv_path.exists():
        with open(csv_path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                price = row.get(PRICE_COLUMN) or row.get(LEGACY_PRICE_COLUMN)
                existing[(row["bydel"], row["year_month"])] = (
                    row["bydel"], row["year_month"], price, row["source"]
                )
    for bydel, year_month, price, source in new_rows:
        existing[(bydel, year_month)] = (bydel, year_month, str(price), source)

    rows_out = sorted(existing.values(), key=lambda r: (r[0], r[1]))
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["bydel", "year_month", PRICE_COLUMN, "source"])
        writer.writerows(rows_out)
    return len(rows_out)


def update_meta(meta_path: Path, source: str, **details: Any) -> None:
    """Record when each source was last fetched in data/bydel_prices_meta.json
    (created if missing). Descriptions of the sources live in README.md."""
    meta: dict[str, Any] = {}
    if meta_path.exists():
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    today = date.today().isoformat()
    meta["last_updated"] = today
    meta.setdefault("sources", {})[source] = {"fetched": today, **details}
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write("\n")


# --------------------------------------------------------------------------
# SSB
# --------------------------------------------------------------------------

def _last_n_quarters(n: int, today: date | None = None) -> list[str]:
    today = today or date.today()
    quarter = (today.month - 1) // 3 + 1
    year = today.year
    # SSB never publishes the current calendar quarter yet (quarterly stats
    # come out after the quarter ends, with a processing delay). So the window
    # is anchored on the last completed quarter, not the current one.
    quarter -= 1
    if quarter == 0:
        quarter, year = 4, year - 1
    quarters = []
    for _ in range(n):
        quarters.append(f"{year}K{quarter}")
        quarter -= 1
        if quarter == 0:
            quarter, year = 4, year - 1
    return list(reversed(quarters))


def fetch_ssb_index(ssb_cfg: dict[str, Any], timeout: float = 20.0) -> list[dict[str, Any]]:
    """Fetch the SSB index (table 07221 by default, see config.yaml).

    NB: SSB publishes quarterly data with a lag — asking for the very latest
    calendar quarter may return an error if SSB has not published it yet.
    That is expected: the caller (main()) treats an SSB failure as
    non-blocking.
    """
    quarters = _last_n_quarters(ssb_cfg["quarters_lookback"])
    body = {
        "query": [
            {"code": "Region", "selection": {"filter": "item", "values": [ssb_cfg["region_code"]]}},
            {"code": "Boligtype", "selection": {"filter": "item", "values": [ssb_cfg["boligtype_code"]]}},
            {"code": "ContentsCode", "selection": {"filter": "item", "values": [ssb_cfg["contents_code"]]}},
            {"code": "Tid", "selection": {"filter": "item", "values": quarters}},
        ],
        "response": {"format": "json-stat2"},
    }
    resp = requests.post(
        ssb_cfg["api_url"], json=body, headers={"User-Agent": ssb_cfg["user_agent"]}, timeout=timeout
    )
    resp.raise_for_status()
    dataset = resp.json()

    tid_dim = dataset["dimension"]["Tid"]["category"]["index"]
    region_label = next(iter(dataset["dimension"]["Region"]["category"]["label"].values()))
    boligtype_label = next(iter(dataset["dimension"]["Boligtype"]["category"]["label"].values()))
    values = dataset["value"]

    rows = []
    for quarter, i in sorted(tid_dim.items(), key=lambda kv: kv[1]):
        rows.append(
            {"quarter": quarter, "boligindeks": values[i], "region": region_label, "boligtype": boligtype_label}
        )
    return rows


def write_ssb_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["quarter", "boligindeks", "region", "boligtype"])
        for r in rows:
            writer.writerow([r["quarter"], r["boligindeks"], r["region"], r["boligtype"]])


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Refreshes data/bydel_prices.csv and data/ssb_oslo_index.csv. "
        "Run by hand, at most once a month."
    )
    parser.add_argument(
        "--only", default=None,
        help="Refresh a single bydel only (exact name from config.yaml), for quick tests.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Fetch and print a summary without writing the CSV/JSON files.",
    )
    parser.add_argument(
        "--skip-ssb", action="store_true", help="Do not refresh data/ssb_oslo_index.csv.",
    )
    args = parser.parse_args(argv)

    config = load_config(PROJECT_ROOT / "config.yaml")
    nordvik_cfg = config["sources"]["nordvikbolig"]
    user_agent = nordvik_cfg["user_agent"]

    try:
        rp = make_robot_parser(nordvik_cfg["robots_txt"])
    except Exception as exc:  # network down, DNS, etc.
        print(f"Could not read robots.txt ({exc}) — not insisting, stopping.", file=sys.stderr)
        return 1

    bydels = config["bydels"]
    if args.only:
        bydels = [b for b in bydels if b["name"] == args.only]
        if not bydels:
            print(f"Bydel not found in config.yaml: {args.only!r}", file=sys.stderr)
            return 1

    targets: list[tuple[str, str]] = [("Sentrum", nordvik_cfg["oslo_citywide_slug"])]
    targets += [(b["name"], b["slug"]) for b in bydels if b["slug"] and b["name"] != "Sentrum"]

    new_rows: list[tuple[str, str, int, str]] = []
    failures: list[str] = []

    for name, slug in targets:
        url = nordvik_cfg["page_template"].format(slug=slug)
        if not rp.can_fetch(user_agent, url):
            print(f"robots.txt disallows {url}, skipping.", file=sys.stderr)
            failures.append(name)
            continue
        try:
            html = fetch_bydel_page(url, user_agent)
            series = extract_price_series(html)
        except (requests.RequestException, DataShapeError) as exc:
            print(f"Failed to fetch '{name}' ({url}): {exc}", file=sys.stderr)
            failures.append(name)
            continue

        source = "nordvikbolig_oslo_avg_fallback" if name == "Sentrum" else "nordvikbolig"
        for point in series:
            new_rows.append((name, point["year_month"], point["price"], source))

        print(f"OK  {name}: {len(series)} points fetched.")
        time.sleep(float(nordvik_cfg.get("request_delay_seconds", 1.0)))

    if not new_rows:
        print("No Nordvikbolig data fetched — existing files left unchanged.", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"\n[dry-run] {len(new_rows)} rows fetched, nothing written to disk.")
    else:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        total = upsert_csv_rows(DATA_DIR / "bydel_prices.csv", new_rows)
        print(f"\ndata/bydel_prices.csv updated ({total} rows in total).")
        update_meta(
            DATA_DIR / "bydel_prices_meta.json", "nordvikbolig",
            url=nordvik_cfg["page_template"].format(slug=nordvik_cfg["oslo_citywide_slug"]),
            rows=total, failed_bydels=failures,
        )

    if not args.skip_ssb:
        try:
            ssb_rows = fetch_ssb_index(config["sources"]["ssb"])
            if args.dry_run:
                print(f"[dry-run] {len(ssb_rows)} SSB quarters fetched, nothing written.")
            else:
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                write_ssb_csv(DATA_DIR / "ssb_oslo_index.csv", ssb_rows)
                print(f"data/ssb_oslo_index.csv updated ({len(ssb_rows)} quarters).")
                update_meta(
                    DATA_DIR / "bydel_prices_meta.json", "ssb",
                    url=config["sources"]["ssb"]["api_url"],
                    quarters=f"{ssb_rows[0]['quarter']}-{ssb_rows[-1]['quarter']}",
                )
        except requests.RequestException as exc:
            print(f"SSB fetch failed (non-blocking, macro benchmark only): {exc}", file=sys.stderr)

    if failures:
        print(
            f"\nFailed bydels: {', '.join(failures)}. "
            f"You can add rows manually to data/bydel_prices.csv if scraping stays broken.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    sys.exit(main())

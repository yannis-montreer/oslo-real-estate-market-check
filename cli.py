#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CLI entry point for oslo-market-check.

Usage:
    python cli.py evaluate --price 4500000 --sqm 52 --bydel "Grünerløkka" \\
        --floor 3 --elevator yes --balcony yes --built-year 1998
    python cli.py project --bydel "Bjerke" --horizon-months 20

See README.md for the full list of options and their limits.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scripts import data_access, evaluate, finn_reference, project_growth, same_property  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
CSV_PATH = PROJECT_ROOT / "data" / "bydel_prices.csv"
SSB_CSV_PATH = PROJECT_ROOT / "data" / "ssb_oslo_index.csv"
FINN_CSV_PATH = PROJECT_ROOT / "data" / "finn_listings.csv"
FINN_DETAILS_PATH = PROJECT_ROOT / "data" / "finn_details.csv"


def _yes_no(value: str) -> bool:
    v = value.strip().lower()
    if v in ("yes", "y", "true", "1"):
        return True
    if v in ("no", "n", "false", "0"):
        return False
    raise ValueError(f"Expected a boolean value (yes/no), got: {value!r}")


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="Rough price check for Oslo apartments, by bydel (city district).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_eval = sub.add_parser(
        "evaluate", help="Compare an existing apartment's asking price with its bydel's market."
    )
    p_eval.add_argument("--price", type=float, required=True, help="Asking price, in NOK.")
    p_eval.add_argument("--sqm", type=float, required=True, help="Floor area, in m².")
    p_eval.add_argument(
        "--bydel", type=str, required=True, help="Bydel name (see config.yaml for the list)."
    )
    p_eval.add_argument(
        "--floor", type=int, default=None,
        help="Apartment floor, counted from 0 (0 = ground floor = Norwegian '1. etasje').",
    )
    p_eval.add_argument("--elevator", type=_yes_no, default=None, help="Elevator in the building (yes/no).")
    p_eval.add_argument("--balcony", type=_yes_no, default=None, help="Has a balcony (yes/no).")
    p_eval.add_argument(
        "--built-year", type=int, default=None, dest="built_year", help="Year of construction."
    )
    p_eval.add_argument(
        "--view",
        "--top-floor-view",
        type=_yes_no,
        default=None,
        dest="top_floor_view",
        help="Open view from the apartment, any floor (yes/no). Flag added beyond the original spec, see README.",
    )
    p_eval.add_argument(
        "--renovated",
        type=_yes_no,
        default=None,
        help="Recently renovated (yes/no). Ignored for buildings from 2015 or later. "
        "Flag added beyond the original spec, see README.",
    )
    p_eval.add_argument(
        "--parking",
        type=_yes_no,
        default=None,
        help="Garage or parking space included (yes/no). Flag added beyond the original spec, see README.",
    )
    p_eval.add_argument(
        "--address",
        type=str,
        default=None,
        help='Street address in Oslo, e.g. "Sinsenveien 27C". Compares with the flats for sale '
        "on the same property (needs the FINN data and network access for the address lookup).",
    )

    p_proj = sub.add_parser(
        "project", help="Project a bydel's price/m² to a given horizon (off-plan purchase)."
    )
    p_proj.add_argument("--bydel", type=str, required=True)
    p_proj.add_argument(
        "--horizon-months", type=int, required=True, dest="horizon_months",
        help="Months from today until delivery.",
    )

    return parser


def _load_context():
    config = data_access.load_config(CONFIG_PATH)
    bydel_data = data_access.load_bydel_prices(CSV_PATH)
    return config, bydel_data


def cmd_evaluate(args) -> int:
    try:
        config, bydel_data = _load_context()
        bydel = data_access.resolve_bydel_name(args.bydel, config)
        same = _same_property(config, bydel, args) if args.address else None
        extra = []
        if same is not None and same.adjustment is not None:
            n = len([x for x in same.listings if not x.is_this_flat])
            extra.append(evaluate.AppliedAdjustment(
                f"same property ({n} listing{'s' if n > 1 else ''})", same.adjustment))
        result = evaluate.evaluate_apartment(
            price=args.price,
            sqm=args.sqm,
            bydel=bydel,
            config=config,
            bydel_data=bydel_data,
            floor=args.floor,
            elevator=args.elevator,
            balcony=args.balcony,
            built_year=args.built_year,
            top_floor_view=args.top_floor_view,
            renovated=args.renovated,
            parking=args.parking,
            extra_adjustments=extra,
        )
    except (
        data_access.MissingDataError,
        data_access.UnknownBydelError,
        data_access.NoDataForBydelError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    disclaimer = config["data"]["precision_disclaimer"]
    print(evaluate.format_evaluation(result, disclaimer))
    if same is not None:
        print(same_property.format_same_property(same))
    _print_finn_reference(config, bydel, args.sqm, args.price)
    return 0


def _lookup_address(address: str, cfg: dict):
    """Kartverket's open address API. Kept separate so tests can replace it."""
    import requests

    with requests.Session() as s:
        return same_property.lookup_address(address, cfg, s.get)


def _same_property(config, bydel: str, args):
    """Same-property comparison, or None (with a note on stderr) if it cannot
    be done. Never makes `evaluate` fail."""
    try:
        rows = finn_reference.load_latest_snapshot(FINN_CSV_PATH)
        details = same_property.load_details(FINN_DETAILS_PATH)
        if not rows or not details:
            print("Note: --address needs data/finn_listings.csv and data/finn_details.csv "
                  "(scripts/fetch_finn.py); same-property comparison skipped.", file=sys.stderr)
            return None
        info = _lookup_address(args.address, config["sources"]["address_api"])
        if info is None:
            print(f"Note: address {args.address!r} not found in Oslo; "
                  "same-property comparison skipped.", file=sys.stderr)
            return None
        return same_property.compare(
            info, rows, details, config, evaluate.bydel_size_reference(config, bydel),
            price=args.price, sqm=args.sqm,
        )
    except Exception as exc:  # network, file or format problem: skip, do not fail
        print(f"Note: same-property comparison skipped ({exc}).", file=sys.stderr)
        return None


def _print_finn_reference(config, bydel: str, sqm: float, price: float) -> None:
    """Optional comparison with current FINN.no asking prices. Only shown if
    data/finn_listings.csv exists; never makes `evaluate` fail."""
    try:
        rows = finn_reference.load_latest_snapshot(FINN_CSV_PATH)
        if not rows:
            return
        finn_cfg = config.get("sources", {}).get("finn", {})
        comparison = finn_reference.compare_with_listings(
            rows, bydel, sqm,
            tolerance=float(finn_cfg.get("similar_size_tolerance", 0.20)),
            min_similar=int(finn_cfg.get("min_similar_listings", 5)),
        )
        if comparison:
            print(finn_reference.format_comparison(comparison, price, sqm))
    except (OSError, KeyError, ValueError):
        return


def cmd_project(args) -> int:
    try:
        config, bydel_data = _load_context()
        bydel = data_access.resolve_bydel_name(args.bydel, config)
        result = project_growth.project_apartment(
            bydel=bydel,
            horizon_months=args.horizon_months,
            config=config,
            bydel_data=bydel_data,
        )
    except (
        data_access.MissingDataError,
        data_access.UnknownBydelError,
        data_access.NoDataForBydelError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    disclaimer = config["data"]["precision_disclaimer"]
    print(project_growth.format_projection(result, disclaimer))
    _print_ssb_reference()

    return 0 if result.scenarios else 1


def _print_ssb_reference() -> None:
    """Optional macro benchmark line (SSB index): purely indicative, must
    never make the `project` command fail if missing or invalid."""
    if not SSB_CSV_PATH.exists():
        return
    try:
        with open(SSB_CSV_PATH, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        if len(rows) < 2:
            return
        first, last = rows[0], rows[-1]
        first_v, last_v = float(first["boligindeks"]), float(last["boligindeks"])
        n_quarters = len(rows) - 1
        if n_quarters <= 0 or first_v <= 0:
            return
        quarterly_rate = (last_v / first_v) ** (1 / n_quarters) - 1
        annual_rate = (1 + quarterly_rate) ** 4 - 1
        print(
            f"\nMacro benchmark — SSB index (table 07221, {first['region']}/{first['boligtype']}, "
            f"{first['quarter']}–{last['quarter']}): {annual_rate * 100:+.1f}%/yr. "
            f"Not bydel-level data, indicative only."
        )
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        return


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "evaluate":
            return cmd_evaluate(args)
        if args.command == "project":
            return cmd_project(args)
    except Exception as exc:  # safety net: never show a raw traceback to the user
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 1


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    sys.exit(main())

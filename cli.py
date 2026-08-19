#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Point d'entrée CLI de oslo-market-check.

Usage:
    python cli.py evaluate --price 4500000 --sqm 52 --bydel "Grünerløkka" \\
        --floor 3 --elevator yes --balcony yes --built-year 1998
    python cli.py project --bydel "Bjerke" --horizon-months 20

Voir README.md pour la liste complète des options et leurs limites.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from scripts import data_access, evaluate, project_growth  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "config.yaml"
CSV_PATH = PROJECT_ROOT / "data" / "bydel_prices.csv"
SSB_CSV_PATH = PROJECT_ROOT / "data" / "ssb_oslo_index.csv"


def _yes_no(value: str) -> bool:
    v = value.strip().lower()
    if v in ("yes", "y", "oui", "true", "1"):
        return True
    if v in ("no", "n", "non", "false", "0"):
        return False
    raise ValueError(f"Valeur booléenne attendue (yes/no), reçu: {value!r}")


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(
        prog="cli.py",
        description="Outil d'évaluation grossière du prix des appartements à Oslo, par bydel.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_eval = sub.add_parser(
        "evaluate", help="Évalue un appartement existant par rapport au marché du bydel."
    )
    p_eval.add_argument("--price", type=float, required=True, help="Prix demandé, en NOK.")
    p_eval.add_argument("--sqm", type=float, required=True, help="Superficie, en m².")
    p_eval.add_argument(
        "--bydel", type=str, required=True, help="Nom du bydel (voir config.yaml pour la liste)."
    )
    p_eval.add_argument(
        "--floor", type=int, default=None, help="Étage de l'appartement (0 = rez-de-chaussée)."
    )
    p_eval.add_argument("--elevator", type=_yes_no, default=None, help="Ascenseur présent (yes/no).")
    p_eval.add_argument("--balcony", type=_yes_no, default=None, help="Balcon présent (yes/no).")
    p_eval.add_argument(
        "--built-year", type=int, default=None, dest="built_year", help="Année de construction."
    )
    p_eval.add_argument(
        "--top-floor-view",
        type=_yes_no,
        default=None,
        dest="top_floor_view",
        help="Dernier étage avec vue dégagée (yes/no). Flag ajouté au-delà du spec initial, voir README.",
    )
    p_eval.add_argument(
        "--renovated",
        type=_yes_no,
        default=None,
        help="Rénové récemment (yes/no). Flag ajouté au-delà du spec initial, voir README.",
    )

    p_proj = sub.add_parser(
        "project", help="Projette le prix/m² d'un bydel à un horizon donné (achat sur plan)."
    )
    p_proj.add_argument("--bydel", type=str, required=True)
    p_proj.add_argument("--horizon-months", type=int, required=True, dest="horizon_months")

    return parser


def _load_context():
    config = data_access.load_config(CONFIG_PATH)
    bydel_data = data_access.load_bydel_prices(CSV_PATH)
    return config, bydel_data


def cmd_evaluate(args) -> int:
    config, bydel_data = _load_context()
    try:
        bydel = data_access.resolve_bydel_name(args.bydel, config)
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
        )
    except (data_access.UnknownBydelError, data_access.NoDataForBydelError, ValueError) as exc:
        print(f"Erreur: {exc}", file=sys.stderr)
        return 1

    disclaimer = config["data"]["precision_disclaimer"]
    print(evaluate.format_evaluation(result, disclaimer))
    return 0


def cmd_project(args) -> int:
    config, bydel_data = _load_context()
    try:
        bydel = data_access.resolve_bydel_name(args.bydel, config)
        result = project_growth.project_apartment(
            bydel=bydel,
            horizon_months=args.horizon_months,
            config=config,
            bydel_data=bydel_data,
        )
    except (data_access.UnknownBydelError, data_access.NoDataForBydelError, ValueError) as exc:
        print(f"Erreur: {exc}", file=sys.stderr)
        return 1

    disclaimer = config["data"]["precision_disclaimer"]
    print(project_growth.format_projection(result, disclaimer))
    _print_ssb_reference()

    return 0 if result.scenarios else 1


def _print_ssb_reference() -> None:
    """Ligne de repère macro optionnelle (indice SSB) : purement indicative,
    ne doit jamais faire échouer la commande `project` si absente/invalide."""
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
            f"\nRepère macro — indice SSB (table 07221, {first['region']}/{first['boligtype']}, "
            f"{first['quarter']}–{last['quarter']}): {annual_rate * 100:+.1f}%/an. "
            f"Pas une donnée bydel, indicatif uniquement."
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
    except Exception as exc:  # filet de sécurité : jamais de traceback brut pour l'utilisateur
        print(f"Erreur inattendue: {exc}", file=sys.stderr)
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

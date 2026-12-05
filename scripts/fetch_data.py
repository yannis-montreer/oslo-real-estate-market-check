# -*- coding: utf-8 -*-
"""
Actualise data/bydel_prices.csv (Nordvikbolig) et data/ssb_oslo_index.csv (SSB).

À LANCER MANUELLEMENT, 1x/mois maximum — pas de cron, pas de boucle, pas de
polling. Voir README.md, section "Mise à jour des données".

Contraintes légales respectées (voir spec) :
  - Uniquement des pages de statistiques déjà agrégées, publiques,
    volontairement publiées par leurs éditeurs (pas d'annonces individuelles,
    pas de fiches de transaction unitaires).
  - robots.txt vérifié programmatiquement avant chaque requête.
  - User-Agent identifiable.
  - Une requête par page cible, avec une pause entre chaque (pas de boucle
    agressive) ; ce script entier n'est censé tourner qu'une fois par mois.
  - Aucune requête vers le site national de petites annonces (CGU
    anti-scraping explicites) ni vers un site de valorisation à paywall.
    La liste nominative des sources interdites est documentée dans
    README.md plutôt que répétée ici, pour ne pas laisser leur nom traîner
    dans plusieurs fichiers de code. Krogsveen n'est PAS scrapé
    automatiquement — cross-check manuel uniquement, documenté dans
    data/bydel_prices_meta.json.

Ce que fait ce script concrètement :
  1. Récupère la page Nordvikbolig de chaque bydel + la page Oslo globale
     (utilisée comme fallback pour "Sentrum", qui n'est pas découpé
     individuellement par la source — voir config.yaml).
  2. Extrait la série de prix depuis le JSON déjà embarqué par le site dans
     <script id="__NEXT_DATA__"> (payload Apollo/GraphQL server-rendered).
     C'est plus robuste qu'un parsing de tableau HTML ou de graphique SVG/
     canvas : la donnée est structurée, pas besoin de deviner un sélecteur
     CSS fragile. Si Nordvikbolig change son framework front-end, cette
     balise disparaîtra et le script échouera PROPREMENT (voir
     DataShapeError plus bas), pas silencieusement.
  3. Upsert dans data/bydel_prices.csv (fusion par clé (bydel, year_month),
     préserve l'historique existant même si la fenêtre glissante du site
     réduit un jour la période couverte).
  4. Récupère l'indice SSB (table 07221) en best-effort ; un échec SSB
     n'empêche pas la mise à jour Nordvikbolig (SSB n'est qu'un repère macro
     indicatif, pas une donnée bloquante).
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
    """La page a été récupérée mais sa structure ne correspond plus à ce que
    le script sait parser (site changé de framework, renommé un champ, etc.)."""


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
    """Parse la balise __NEXT_DATA__ et retourne [{"year_month", "price"}, ...].

    Structure attendue (constatée le 2026-08-19) :
      props.apolloState.ROOT_QUERY["priceStatistics({...})"].indexes
      -> liste de {"dato": "YYYY-MM-DDT...", "snittKvmPris": float, ...}
    """
    soup = BeautifulSoup(html, "html.parser")
    script = soup.find("script", id="__NEXT_DATA__")
    if script is None or not script.string:
        raise DataShapeError(
            "Balise <script id='__NEXT_DATA__'> introuvable — la structure de "
            "la page a probablement changé."
        )
    try:
        payload = json.loads(script.string)
        root_query = payload["props"]["apolloState"]["ROOT_QUERY"]
        key = next(k for k in root_query if k.startswith("priceStatistics("))
        indexes = root_query[key]["indexes"]
        if not isinstance(indexes, list):
            raise DataShapeError("Champ 'indexes' inattendu (pas une liste).")
    except (KeyError, TypeError, json.JSONDecodeError) as exc:
        raise DataShapeError(f"Structure JSON inattendue dans __NEXT_DATA__: {exc}") from exc
    except StopIteration as exc:
        raise DataShapeError("Champ 'priceStatistics(...)' introuvable dans ROOT_QUERY.") from exc

    rows = []
    for entry in indexes:
        try:
            rows.append({"year_month": entry["dato"][:7], "price": round(entry["snittKvmPris"])})
        except (KeyError, TypeError) as exc:
            raise DataShapeError(f"Entrée 'indexes' malformée: {entry!r} ({exc})") from exc
    return rows


# --------------------------------------------------------------------------
# CSV upsert
# --------------------------------------------------------------------------

def upsert_csv_rows(csv_path: Path, new_rows: list[tuple[str, str, int, str]]) -> int:
    """Fusionne new_rows = [(bydel, year_month, price, source), ...] dans le
    CSV existant, clé (bydel, year_month), et réécrit trié. Retourne le
    nombre total de lignes après fusion."""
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


def update_meta_last_updated(meta_path: Path) -> None:
    if not meta_path.exists():
        return
    with open(meta_path, encoding="utf-8") as f:
        meta = json.load(f)
    today = date.today().isoformat()
    meta["last_updated"] = today
    meta.setdefault("sources", {}).setdefault("nordvikbolig", {})["fetched"] = today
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
    # Le trimestre calendaire en cours n'est jamais encore publié par SSB
    # (les stats trimestrielles paraissent après la fin du trimestre, avec un
    # délai de traitement). On ancre donc la fenêtre sur le dernier trimestre
    # déjà terminé, pas le trimestre courant.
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
    """Récupère l'indice SSB (table 07221 par défaut, voir config.yaml).

    NB: SSB publie ses données trimestriellement avec un décalage — demander
    le tout dernier trimestre calendaire peut renvoyer une erreur si SSB ne
    l'a pas encore publié. C'est attendu : l'appelant (main()) traite un
    échec SSB comme non bloquant.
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
        description="Actualise data/bydel_prices.csv et data/ssb_oslo_index.csv. "
        "À lancer manuellement, 1x/mois maximum."
    )
    parser.add_argument(
        "--only", default=None,
        help="Ne rafraîchir qu'un seul bydel (nom exact de config.yaml), pour tester rapidement.",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Récupère et affiche un résumé sans écrire les fichiers CSV/JSON.",
    )
    parser.add_argument(
        "--skip-ssb", action="store_true", help="Ne pas rafraîchir data/ssb_oslo_index.csv.",
    )
    args = parser.parse_args(argv)

    config = load_config(PROJECT_ROOT / "config.yaml")
    nordvik_cfg = config["sources"]["nordvikbolig"]
    user_agent = nordvik_cfg["user_agent"]

    try:
        rp = make_robot_parser(nordvik_cfg["robots_txt"])
    except Exception as exc:  # réseau indisponible, DNS, etc.
        print(f"Impossible de lire robots.txt ({exc}) — on n'insiste pas, arrêt.", file=sys.stderr)
        return 1

    bydels = config["bydels"]
    if args.only:
        bydels = [b for b in bydels if b["name"] == args.only]
        if not bydels:
            print(f"Bydel inconnu dans config.yaml: {args.only!r}", file=sys.stderr)
            return 1

    targets: list[tuple[str, str]] = [("Sentrum", nordvik_cfg["oslo_citywide_slug"])]
    targets += [(b["name"], b["slug"]) for b in bydels if b["slug"] and b["name"] != "Sentrum"]

    new_rows: list[tuple[str, str, int, str]] = []
    failures: list[str] = []

    for name, slug in targets:
        url = nordvik_cfg["page_template"].format(slug=slug)
        if not rp.can_fetch(user_agent, url):
            print(f"robots.txt interdit {url}, on saute.", file=sys.stderr)
            failures.append(name)
            continue
        try:
            html = fetch_bydel_page(url, user_agent)
            series = extract_price_series(html)
        except (requests.RequestException, DataShapeError) as exc:
            print(f"Échec récupération '{name}' ({url}): {exc}", file=sys.stderr)
            failures.append(name)
            continue

        source = "nordvikbolig_oslo_avg_fallback" if name == "Sentrum" else "nordvikbolig"
        for point in series:
            new_rows.append((name, point["year_month"], point["price"], source))

        print(f"OK  {name}: {len(series)} points récupérés.")
        time.sleep(float(nordvik_cfg.get("request_delay_seconds", 1.0)))

    if not new_rows:
        print("Aucune donnée Nordvikbolig récupérée — fichiers existants non modifiés.", file=sys.stderr)
        return 1

    if args.dry_run:
        print(f"\n[dry-run] {len(new_rows)} lignes récupérées, rien écrit sur disque.")
    else:
        total = upsert_csv_rows(DATA_DIR / "bydel_prices.csv", new_rows)
        print(f"\ndata/bydel_prices.csv mis à jour ({total} lignes au total).")
        update_meta_last_updated(DATA_DIR / "bydel_prices_meta.json")

    if not args.skip_ssb:
        try:
            ssb_rows = fetch_ssb_index(config["sources"]["ssb"])
            if args.dry_run:
                print(f"[dry-run] {len(ssb_rows)} trimestres SSB récupérés, rien écrit.")
            else:
                write_ssb_csv(DATA_DIR / "ssb_oslo_index.csv", ssb_rows)
                print(f"data/ssb_oslo_index.csv mis à jour ({len(ssb_rows)} trimestres).")
        except requests.RequestException as exc:
            print(f"Échec récupération SSB (non bloquant, repère macro seulement): {exc}", file=sys.stderr)

    if failures:
        print(
            f"\nBydels en échec: {', '.join(failures)}. "
            f"Ajout manuel possible dans data/bydel_prices.csv si le scraping reste cassé.",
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

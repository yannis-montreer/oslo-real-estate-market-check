# oslo-market-check

Outil grossier (script CLI, pas d'UI) pour situer le prix demandé d'un
appartement à Oslo par rapport au marché local de son bydel, et pour
projeter grossièrement où sera ce marché à horizon 1,5–2 ans (achat sur
plan).

**Ce n'est pas un outil de valorisation professionnel.** Précision visée :
ordre de grandeur (±10-15%), pas un chiffre au kroner près. Voir
[Limites du modèle](#limites-du-modèle) avant de s'en servir pour une vraie
décision d'achat.

## Installation

Python 3.10+ requis (le code utilise `list[str] | None`, syntaxe disponible
dès 3.10 grâce à `from __future__ import annotations` présent dans tous les
modules — mais testé concrètement avec **Python 3.12**).

```bash
cd oslo-market-check
python -m venv .venv
.venv\Scripts\activate          # Windows (PowerShell : .venv\Scripts\Activate.ps1)
# source .venv/bin/activate     # macOS/Linux
pip install -r requirements.txt
```

Vérifier que tout fonctionne :

```bash
pytest
```

46 tests, tous verts au moment de la livraison.

## Utilisation

### Évaluer un appartement existant

```bash
python cli.py evaluate --price 4500000 --sqm 52 --bydel "Grünerløkka" \
  --floor 3 --elevator yes --balcony yes --built-year 1998
```

```
Bydel: Grünerløkka
Prix/m² moyen du quartier: 106 786 NOK (moyenne de 4 points, 2025-07 → 2026-04)
Prix/m² de l'appartement: 86 538 NOK
Référence ajustée (taille 52m² +5%, ascenseur +3%, balcon +4%): 119 135 NOK

Verdict: EN-DESSOUS DU marché ajusté, d'environ -27%
(comparaison brute au quartier seul: -19%)
⚠ Données datées : le point le plus récent (2026-04) a 8 mois. Le marché a pu bouger depuis — relancez scripts/fetch_data.py si une donnée plus récente est publiée.
⚠ Estimation grossière, ±10-15%. Ne remplace pas une évaluation professionnelle.
```

**Référence du quartier = moyenne des derniers mois, pas le seul dernier
point.** Un trimestre isolé varie souvent de ±5% au niveau bydel ; l'outil
moyenne donc tous les points des `reference_window_months: 9` derniers mois
(≈ 4 trimestres pour un bydel, 10 mois pour le fallback Sentrum mensuel).
Mettre `0` dans `config.yaml` pour revenir au seul dernier point. Si la
donnée la plus récente a plus de `stale_data_warning_months: 6` mois, un
avertissement "Données datées" s'affiche.

**Moyenne, pas médiane.** La source (Nordvikbolig, champ `snittKvmPris`)
publie un prix/m² *moyen* (« snitt »). Une moyenne est tirée vers le haut par
quelques ventes très chères — à garder en tête dans Frogner ou Vestre Aker.

Le terme "taille 52m² +5%" est calculé automatiquement (voir plus bas) : les
flags qualitatifs, eux, restent tous optionnels :

```bash
python cli.py evaluate --price 4500000 --sqm 52 --bydel "Grünerløkka"
```

Sans eux, l'outil compare au prix moyen du quartier ajusté par la seule
taille et le signale dans la sortie ("aucun flag qualitatif fourni").

Flags disponibles pour `evaluate` :

| Flag | Type | Effet |
|---|---|---|
| `--price` (obligatoire) | NOK | Prix demandé |
| `--sqm` (obligatoire) | m² | Superficie — sert aussi à l'ajustement de taille automatique, voir ci-dessous |
| `--bydel` (obligatoire) | texte | Nom du bydel (insensible à la casse) |
| `--floor` | entier | `0` = rez-de-chaussée → -3% sur la référence |
| `--elevator` | yes/no | Ascenseur → +3% |
| `--balcony` | yes/no | Balcon → +4% |
| `--built-year` | année | `>2015` → +5% ; `<1960` → -5% (jamais les deux) |
| `--top-floor-view` * | yes/no | Dernier étage + vue dégagée → +5% |
| `--renovated` * | yes/no | Rénové récemment → +5% (même règle que `>2015`) |

`*` = flags ajoutés au-delà des quatre nommés dans le spec initial — voir
[Écarts par rapport au spec](#écarts-par-rapport-au-spec).

**Ajustement de taille automatique (pas un flag, toujours actif).** Les
petites surfaces se vendent plus cher au m² que les grandes, à peu près
partout — l'outil corrige la référence en conséquence, sans qu'il y ait
besoin de le demander puisque `--sqm` est déjà obligatoire :

```
ajustement = (size_reference_sqm / sqm) ** size_elasticity - 1
```

`size_reference_sqm: 65` (taille "neutre") et `size_elasticity: 0.20`
(force de l'effet) sont dans `config.yaml`, réglables comme le reste — ce
sont des valeurs de départ heuristiques, pas mesurées sur nos données (voir
[Limites du modèle](#limites-du-modèle)). Mettre `size_elasticity: 0`
désactive complètement cet ajustement.

### Projeter un bydel pour un achat sur plan

```bash
python cli.py project --bydel "Bjerke" --horizon-months 20
```

```
Bydel: Bjerke
Tendance annualisée (régression sur 12 points, 33 mois): 3.6%/an (±1.1 pt)
Dernière donnée: 2026-04 (valeur de tendance 86 645 NOK/m², observée 84 838 NOK/m²)
Horizon: 20 mois à partir d'aujourd'hui → livraison ~2028-08
  (dernière donnée vieille de 8 mois : extrapolation totale de 28 mois)
Décote on-plan: -4%

Projection prix/m² moyen à la livraison:
  Scénario bas (1.6%/an)           86 272 NOK/m²
  Scénario central (3.6%/an)       90 287 NOK/m²
  Scénario haut (5.6%/an)          94 408 NOK/m²
⚠ Projection basée sur extrapolation de tendance historique. Ne tient pas compte des taux d'intérêt futurs ni de l'offre neuve locale.
⚠ Estimation grossière, ±10-15%. Ne remplace pas une évaluation professionnelle.

Repère macro — indice SSB (table 07221, Oslo med Bærum/Blokkleiligheter, 2023K1–2026K2): +3.4%/an. Pas une donnée bydel, indicatif uniquement.
```

**Méthode de tendance.** Régression log-linéaire (moindres carrés de
log(prix) sur le temps réel en mois) sur tous les points des
`lookback_months_for_growth` derniers mois. Le "±x pt" est l'écart-type du
taux estimé : s'il dépasse l'écart bas/haut (`growth_rate_variance`), les
scénarios sous-estiment l'incertitude. La projection part de la valeur de la
droite de tendance au dernier point (pas du dernier point brut, bruité).

**`--horizon-months` se compte à partir d'aujourd'hui**, pas de la dernière
donnée : si celle-ci a 8 mois, un horizon de 20 mois donne 28 mois
d'extrapolation, et la sortie l'affiche.

La dernière ligne (repère SSB) est purement indicative et n'apparaît que si
`data/ssb_oslo_index.csv` est présent et lisible — elle ne fait jamais
échouer la commande.

### Bydel inconnu

```bash
python cli.py evaluate --price 1000000 --sqm 50 --bydel "Pas Un Bydel"
```

```
Erreur: Bydel inconnu : 'Pas Un Bydel'. Bydels disponibles : Alna, Bjerke, Frogner, Gamle Oslo, Grorud, Grünerløkka, Nordre Aker, Nordstrand, Sagene, Sentrum, St. Hanshaugen, Stovner, Søndre Nordstrand, Ullern, Vestre Aker, Østensjø
```

Code de sortie 1, message clair sur stderr, jamais de stack trace.

## Mise à jour des données

`data/bydel_prices.csv` est peuplé au moment de la livraison (2026-08-19,
216 lignes couvrant les 16 bydels). Pour rafraîchir :

```bash
python scripts/fetch_data.py
```

**À lancer manuellement, une fois par mois maximum.** Pas de cron, pas de
tâche planifiée fournie, pas de polling — c'est volontaire (voir
contraintes légales ci-dessous). Options utiles :

- `--only "Bjerke"` : ne rafraîchir qu'un seul bydel (tests rapides)
- `--dry-run` : récupère et affiche sans rien écrire sur disque
- `--skip-ssb` : n'actualise pas `data/ssb_oslo_index.csv`

Le script échoue *proprement* bydel par bydel : si la structure d'une page
Nordvikbolig change, ce bydel-là est signalé en erreur (code de sortie 2) et
les autres continuent — le CSV existant n'est jamais écrasé par des données
partielles ou corrompues. En dernier recours, on peut toujours ajouter/
corriger une ligne à la main dans `data/bydel_prices.csv` (format simple :
`bydel,year_month,price_per_sqm_avg,source` ; l'ancien nom de colonne
`price_per_sqm_median` reste accepté en lecture).

## Limites du modèle

- **C'est une heuristique, pas une régression.** Les pondérations
  d'ajustement (`config.yaml`), y compris la courbe de taille, sont des
  points de départ raisonnables, pas des coefficients calibrés
  statistiquement. À corriger au fil de l'usage réel — c'est explicitement
  l'esprit du projet.
- **Le bydel reste une zone large.** Un micro-secteur premium au sein d'un
  grand bydel hétérogène (ex. Vinderen, quartier pavillonnaire cossu dans
  Vestre Aker, qui va de Smestad à Holmenkollen) peut s'écarter fortement de
  la moyenne de tout le bydel — un écart de +60-80% dans ce cas n'indique pas
  forcément que le prix est déraisonnable, juste que le référentiel "bydel"
  est trop grossier pour cette adresse précise. Aucun ajustement dans
  `config.yaml` ne corrige ce problème d'échelle ; seule une vraie
  estimation locale (courtier, eiendomsverdi.no) le peut.
- **Les séries par bydel sont trimestrielles, pas mensuelles.** Nordvikbolig
  publie un point tous les ~3 mois par bydel (volume de ventes trop faible
  pour un indice mensuel fiable à cette échelle). Seule la moyenne Oslo
  globale (utilisée en fallback pour "Sentrum") est mensuelle. Le calcul de
  croissance dans `project_growth.py` s'appuie sur le temps réellement
  écoulé entre points, pas sur un nombre de lignes — donc reste correct
  malgré cet espacement irrégulier, mais moins de points = moins fiable
  (l'écart-type affiché le reflète).
- **`Sentrum` n'a pas de donnée propre.** Nordvikbolig ne découpe pas ce
  bydel individuellement (confirmé en listant les bydels disponibles sur le
  site). Les lignes `Sentrum` du CSV utilisent la moyenne Oslo globale comme
  proxy — `evaluate.py` l'affiche explicitement en avertissement à chaque
  utilisation de ce bydel.
- **`--elevator` ne vérifie pas "immeuble >3 étages".** Le spec conditionnait
  le bonus ascenseur à un immeuble de plus de 3 étages, mais aucun flag CLI
  ne capture la hauteur totale de l'immeuble. En pratique : le bonus
  s'applique dès que `--elevator yes` est fourni, sur l'hypothèse que
  l'utilisateur ne le renseigne que quand c'est pertinent.
- **Krogsveen n'est pas scrapé automatiquement** (voir plus bas). Le
  recoupement n'est fait qu'une fois, à la main, au moment du développement.
- **L'indice SSB (table 07221) est un indice, pas un prix NOK/m².** Il sert
  uniquement de repère macro affiché à titre indicatif dans `project`, il
  n'entre dans aucun calcul de `evaluate` ou `project`.
- Le disclaimer `±10-15%` est lui-même une estimation grossière de la marge
  d'erreur, pas une valeur mesurée sur ce jeu de données précis.

## Sources de données (V1)

| Source | Rôle | Détails |
|---|---|---|
| [Nordvikbolig](https://www.nordvikbolig.no/prisstatistikk/oslo-fylke/oslo) | Primaire, scrapée automatiquement | Prix/m² moyen (`snittKvmPris`) par bydel + historique. Donnée lue depuis le JSON déjà embarqué dans chaque page (`__NEXT_DATA__`), pas de parsing de tableau/graphique fragile. |
| [Krogsveen](https://www.krogsveen.no/prisstatistikk/oslo-monthly) | Recoupement manuel uniquement | Chiffre Oslo global vérifié à la main le 2026-08-19 : identique à Nordvikbolig (100 590 NOK/m², -0,4%/an, 953 ventes/mois) — cohérent, les deux republient les mêmes stats agrégées (Eiendom Norge / Eiendomsverdi AS / Finn.no). Pas de donnée structurée trouvée sans exécuter le JS du graphique interactif → non intégrée au scraping automatique pour rester simple et fiable. |
| [SSB, table 07221](https://data.ssb.no/api/v0/no/table/07221) | Calibration macro, indicative | Indice des prix (base 2015=100), Oslo med Bærum / Blokkleiligheter, trimestriel. API ouverte, pas de clé. |

Détails complets, dates de récupération et notes d'extraction dans
[`data/bydel_prices_meta.json`](data/bydel_prices_meta.json).

### Contraintes légales respectées

- Aucun scraping du site national de petites annonces immobilières (CGU
  anti-scraping explicites), ni contournement de paywall sur les sites de
  valorisation automatisée.
- Uniquement des pages de **statistiques déjà agrégées**, publiques,
  volontairement publiées par leurs éditeurs — jamais d'annonce individuelle
  ni de fiche de transaction unitaire.
- `robots.txt` vérifié **programmatiquement** avant chaque requête
  (`scripts/fetch_data.py::make_robot_parser`), pas juste documenté.
- User-Agent identifiable : `oslo-market-check-tool/1.0 (usage personnel)`.
- Fréquence basse : une requête par page cible, pause entre chaque, script
  entier destiné à tourner au plus 1x/mois, à la main.

## Hors scope V1 (documenté, pas implémenté)

- Intégration API Kartverket/Ambita/Eiendomsverdi (accès B2B sur
  candidature).
- Scraping du site national de petites annonces ou de tout site à
  paywall/CGU restrictives.
- Interface web ou dashboard.
- Mise à jour automatique en temps réel des données (cron, webhook...).
- Régression hédonique multi-variable ou tout modèle ML — la V1 reste
  heuristique et paramétrable à la main dans `config.yaml`.
- Scraping automatique de Krogsveen (cross-check manuel seulement, voir
  ci-dessus).

## Écarts par rapport au spec

Écarts volontaires, documentés ici plutôt que silencieux :

1. **Ajustement de taille automatique ajouté** (`adjustments.size_reference_sqm`
   / `size_elasticity` dans `config.yaml`, voir
   [Utilisation](#évaluer-un-appartement-existant)) : le spec ne le prévoyait
   pas, ajouté suite à un usage réel où l'absence d'effet de taille rendait
   la comparaison bydel-large encore plus trompeuse sur une petite surface.
   Pas de flag CLI dédié : `--sqm` étant déjà obligatoire, l'ajustement est
   systématique plutôt qu'optionnel — contrairement aux facteurs qualitatifs,
   qui restent tous facultatifs comme demandé. Valeurs de départ
   heuristiques, non calibrées (voir [Limites du modèle](#limites-du-modèle)
   pour la piste SSB non retenue).
2. **Deux flags CLI ajoutés** (`--top-floor-view`, `--renovated`) : sans
   eux, 2 des 6 règles de `config.yaml` (dernier étage+vue, rénové) ne
   seraient jamais atteignables depuis les quatre flags nommés dans le spec
   (`--floor` seul ne dit pas si c'est le dernier étage d'un immeuble, ni
   s'il y a une vue dégagée).
3. **`scripts/data_access.py` ajouté**, hors de l'arborescence initiale :
   chargement de `config.yaml`/`bydel_prices.csv` et résolution du nom de
   bydel, partagés par `evaluate.py`, `project_growth.py` et `cli.py`. Évite
   de dupliquer cette logique dans les deux scripts métier.
4. **`data/ssb_oslo_index.csv` ajouté** : le spec demande d'utiliser l'API
   SSB pour "calibrer la tendance macro Oslo globale" mais ne prévoit pas de
   fichier dédié dans l'arborescence. Un indice (base 2015) ne peut pas
   partager le schéma NOK/m² de `bydel_prices.csv` sans fabriquer un chiffre
   de prix non mesuré — stocké séparément plutôt que forcé dans le même
   fichier.
5. **Seuil neutre de verdict** (`data.verdict_neutral_band_pct: 3` dans
   `config.yaml`) : un écart de +0,1% affiché comme franchement "AU-DESSUS"
   du marché serait trompeur pour un outil qui revendique ±10-15% de marge
   d'erreur. En-dessous de ce seuil, le verdict est "ALIGNÉ SUR" plutôt que
   AU-DESSUS/EN-DESSOUS.
6. **Granularité trimestrielle, pas mensuelle, au niveau bydel** — ce n'est
   pas un choix mais une contrainte de la source réelle (voir
   [Limites du modèle](#limites-du-modèle)). Le calcul de croissance est
   conçu pour rester correct malgré ça.

Tout le reste (arborescence des fichiers, schéma CSV, formules
d'ajustement, structure de sortie, disclaimer, hors-scope) suit le spec
tel quel.

## Structure du projet

```
oslo-market-check/
├── data/
│   ├── bydel_prices.csv        # série historique prix/m² moyen par bydel (216 lignes, 16 bydels)
│   ├── bydel_prices_meta.json  # dates de mise à jour, sources, notes
│   └── ssb_oslo_index.csv      # indice SSB (repère macro, hors spec initial — voir ci-dessus)
├── scripts/
│   ├── data_access.py          # chargement config/CSV, résolution bydel (hors spec initial)
│   ├── fetch_data.py           # actualisation manuelle des données
│   ├── evaluate.py             # logique de scoring
│   └── project_growth.py       # projection de tendance
├── tests/
│   ├── conftest.py
│   ├── test_evaluate.py
│   ├── test_project_growth.py
│   └── test_cli.py             # tests d'intégration bout-en-bout (hors spec initial)
├── cli.py                      # point d'entrée
├── config.yaml                 # tous les paramètres ajustables
├── requirements.txt
└── README.md
```

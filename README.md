# oslo-market-check

A rough tool (CLI script, no UI) to place an Oslo apartment's asking price
against the local market of its *bydel* (city district), and to roughly
project where that market will be 1.5–2 years out (off-plan purchase).

**This is not a professional valuation tool.** Target accuracy: order of
magnitude (±10-15%), not a figure to the krone. Read
[Model limitations](#model-limitations) before using it for a real
purchase decision.

## Installation

Python 3.10+ required (the code uses `list[str] | None`, available from
3.10 thanks to `from __future__ import annotations` in every module — but
actually tested with **Python 3.12**).

```bash
cd oslo-market-check
python -m venv .venv
.venv\Scripts\activate          # Windows (PowerShell: .venv\Scripts\Activate.ps1)
# source .venv/bin/activate     # macOS/Linux
pip install -r requirements.txt
```

Download the data (the repository ships code only, no data — see
[Your data stays local](#your-data-stays-local)):

```bash
python scripts/fetch_data.py
```

Check that everything works (the tests use synthetic data in
`tests/fixtures/`, so they also pass before the first download):

```bash
pytest
```

53 tests, all green at the time of delivery.

## Usage

### Evaluate an existing apartment

```bash
python cli.py evaluate --price 4500000 --sqm 52 --bydel "Grünerløkka" \
  --floor 3 --elevator yes --balcony yes --built-year 1998
```

```
Bydel: Grünerløkka
Neighbourhood average price/m²: 106 949 NOK (average of 4 points, 2025-10 → 2026-07)
Apartment price/m²: 86 538 NOK
Adjusted reference (size 52m² vs typical 58m² +3%, elevator +1%, balcony +1%, not ground floor +1%, not high floor -1%, built before 2015 -7%): 104 360 NOK

Verdict: BELOW the adjusted market, by about -17%
(raw comparison with the neighbourhood alone: -19%)
⚠ Rough estimate, ±10-15%. Not a substitute for a professional valuation.
```

If `data/finn_listings.csv` exists (see `scripts/fetch_finn.py`), a
comparison with current FINN.no asking prices follows:

```
FINN.no asking prices now (2026-12-06, 187 apartments for sale in Grünerløkka):
  median, whole bydel:  104 867 NOK/m²
  median, similar size (42–62 m², 74 listings): 103 654 NOK/m²
  this apartment: 86 538 NOK/m² (-17% vs similar size)
  Asking prices incl. shared debt, not sale prices. Indicative only, does not change the verdict above.
```

**Same property (`--address`).** With an address, `evaluate` looks it up
in Kartverket's open address API (one request, no key) to get the
property's ID in the matrikkel (kommune-gårdsnummer-bruksnummer) and its
flat numbers. It then lists the FINN flats for sale on the same property
(same building, or same co-op plot) and compares each with what the model
expects for it: its FINN area's median asking price per m², corrected for
size and the same features as above. If they are asked, say, 10% above
that, the building itself is probably worth more than its area (condition,
street, light). Part of that gap goes into the reference: half with one
other flat for sale, two thirds with two, three quarters with three
(`same_property.shared_share: 0.5`). Why half: on the FINN data, flats on
one property share about half of the price spread the model cannot
explain (54% over 294 properties; 51% leaving new builds out). On those
flats, using the other flats of the property cut the median error from
11.1% to 8.4%. If the flat you evaluate is itself on FINN (same size,
price within 1%), it is left out. No other flat for sale, unknown address
or no network: no correction, and `evaluate` carries on.

```
python cli.py evaluate --price 4700000 --sqm 45 --bydel Frogner --floor 3   --elevator yes --built-year 1935 --address "Parkveien 64"

Same property: Parkveien 64 = matrikkel 301-209-11 (234 flats: H0101, H0102, …)
  For sale on FINN now (asking price incl. shared debt, vs what the model expects for each):
  - Parkveien 64, floor 3, 27 m²: 153 554 NOK/m², +10% vs expected
  - Parkveien 64, floor 5, 49 m²: 113 893 NOK/m², -8% vs expected
  …
  On average -1% vs expected; 86% of that is applied to the reference above (-1%).
```

**The neighbourhood reference is an average of recent months, not the
latest point alone.** A single quarter often moves ±5% at bydel level, so
the tool averages every point from the last `reference_window_months: 9`
months (≈ 4 quarters for a bydel, 10 months for the monthly Sentrum
fallback). Set it to `0` in `config.yaml` to go back to the latest point
only. If the most recent data is more than `stale_data_warning_months: 6`
months old, a "Stale data" warning is shown.

**Average, not median.** The source (Nordvikbolig, field `snittKvmPris`)
publishes an *average* price/m² ("snitt"). An average is pulled up by a few
very expensive sales — keep that in mind in Frogner or Vestre Aker.

The "size 52m² vs typical 58m² +3%" term is computed automatically (see below); the
qualitative flags all remain optional:

```bash
python cli.py evaluate --price 4500000 --sqm 52 --bydel "Grünerløkka"
```

Without them, the tool compares against the neighbourhood average price
adjusted for size only, and says so in the output ("No qualitative flag
given").

Flags available for `evaluate`:

| Flag | Type | Measured effect | Applied if yes / if no |
|---|---|---|---|
| `--price` (required) | NOK | Asking price | |
| `--sqm` (required) | m² | Floor area — also drives the automatic size adjustment, see below | |
| `--bydel` (required) | text | Bydel name (case-insensitive) | |
| `--floor` | integer, from `0` (ground floor = Norwegian "1. etasje") | ground floor −3.8%; floor 4+ +3.8% | ground: −3.0% / +0.8%; 4+: +3.0% / −0.8% |
| `--elevator` | yes/no | +1.6% (uncertain) | +0.8% / −0.8% |
| `--balcony` | yes/no | +3.2% | +0.8% / −2.4% |
| `--built-year` | year | 2015 or later +31% | +24.5% / −6.5% |
| `--view` * | yes/no | open view, any floor, +6.2% | +3.7% / −2.5% |
| `--parking` * | yes/no | garage / parking space +5.1% | +3.2% / −1.9% |
| `--renovated` * | yes/no | heuristic +5%, buildings before 2015 only | +5% / 0 |
| (built before 1960, not renovated) | | heuristic −5% | −5% / 0 |
| `--address` * | text, e.g. `"Sinsenveien 27C"` | the building: flats for sale on the same property, see below | half or more of their gap vs the model, at most ±20% |

`*` = flags added beyond the four named in the original spec — see
[Deviations from the spec](#deviations-from-the-spec). `--top-floor-view`
still works as the old name of `--view`.

**Where the numbers come from.** The measured effects come from
`scripts/calibrate_finn.py` (1,725 FINN.no apartments, 2026-12-06 snapshot,
each compared with an otherwise similar apartment in the same area), and
are stored in `config.yaml` (`adjustments`). The bydel average already
contains the usual mix of features — three flats in four have a balcony,
one in five is a new build — so each effect is **centred** on how common
the feature is (`adjustments.shares`): a flat *with* a balcony is only a
little above the average flat, one *without* is clearly below it. That is
why both "yes" and "no" move the reference, while a flag you leave out
changes nothing.

**Automatic size adjustment (not a flag, always on).** Small units sell for
more per m² than large ones, almost everywhere — the tool corrects the
reference accordingly, with no need to ask since `--sqm` is already
required:

```
adjustment = (size_reference_sqm / sqm) ** size_elasticity - 1
```

The neutral size (`size_reference_sqm`) is **set per bydel** in
`config.yaml`: it is the average size of the apartments sold in that bydel
in 2023–2025, from Oslo kommune's statistics bank (table BOL018). This
matters because a bydel's average price/m² already reflects its own mix of
unit sizes — flats sold in Sagene average 55 m², in Vestre Aker 85 m². The
same 52 m² flat is about typical in Sagene (+1%) but small for Vestre Aker
(+10%). Sentrum uses the Oslo-wide figure (64.7 m²), because its price
reference is the Oslo-wide average too. `adjustments.size_reference_sqm: 65`
is only the fallback for a bydel without its own value.

`size_elasticity: 0.23` (strength of the effect) is measured from the FINN
data by `scripts/calibrate_finn.py` (95% range 0.20–0.25).
Setting `size_elasticity: 0` disables this adjustment completely.

### Project a bydel for an off-plan purchase

```bash
python cli.py project --bydel "Bjerke" --horizon-months 20
```

```
Bydel: Bjerke
Annualised trend (regression on 12 points, 33 months): 3.6%/yr (±1.1 pt)
Latest data: 2026-04 (trend value 86 645 NOK/m², observed 84 838 NOK/m²)
Horizon: 20 months from today → delivery ~2028-08
  (latest data is 8 months old: total extrapolation of 28 months)
New-build premium: +10%, off-plan risk discount: -4% (net +5.6% over resale)

Average price/m² at delivery (NOK)    resale  fair off-plan
  Low scenario (1.6%/yr)              89 866         94 899
  Central scenario (3.6%/yr)          94 049         99 316
  High scenario (5.6%/yr)             98 341        103 848
Compare a developer's asking price/m² with the 'fair off-plan' column; 'resale' is what a comparable existing home is expected to fetch.
⚠ Projection based on extrapolating the historical trend. Does not account for future interest rates or new local housing supply.
⚠ Rough estimate, ±10-15%. Not a substitute for a professional valuation.

Macro benchmark — SSB index (table 07221, Oslo med Bærum/Blokkleiligheter, 2023K1–2026K2): +3.4%/yr. Not bydel-level data, indicative only.
```

**Trend method.** Log-linear regression (least squares of log(price)
against actual time in months) over every point in the last
`lookback_months_for_growth` months. The "±x pt" is the standard error of
the estimated rate: if it exceeds the low/high spread
(`growth_rate_variance`), the scenarios understate the uncertainty. The
projection starts from the trend line's value at the latest point (not the
raw, noisy latest point).

**Resale vs fair off-plan price.** All the price data (Nordvikbolig, SSB)
covers *resale* homes, and new builds usually sell at a premium per m² over
comparable resale homes. So each scenario shows two figures:

```
resale         = projected resale market at delivery
fair off-plan  = resale × (1 + new_build_premium) × (1 + off_plan_risk_discount)
```

`new_build_premium: 0.10` and `off_plan_risk_discount: -0.04` live in
`config.yaml` (`on_plan`). The premium is a heuristic: SSB's last published
comparison (detached houses, not apartments) put Oslo new builds roughly
10–13% above resale in 2017–2018 and almost level in 2019, so the gap moves
with the market. If you know current prices for comparable new projects
nearby, use those instead. The risk discount is what a buyer should ask for
waiting until delivery without being able to inspect the finished home.

**`--horizon-months` is counted from today**, not from the latest data
point: if that point is 8 months old, a 20-month horizon means 28 months of
extrapolation, and the output says so.

The last line (SSB benchmark) is purely indicative and only appears if
`data/ssb_oslo_index.csv` exists and is readable — it never makes the
command fail.

### Unknown bydel

```bash
python cli.py evaluate --price 1000000 --sqm 50 --bydel "Not A Bydel"
```

```
Error: Unknown bydel: 'Not A Bydel'. Available bydels: Alna, Bjerke, Frogner, Gamle Oslo, Grorud, Grünerløkka, Nordre Aker, Nordstrand, Sagene, Sentrum, St. Hanshaugen, Stovner, Søndre Nordstrand, Ullern, Vestre Aker, Østensjø
```

Exit code 1, clear message on stderr, never a stack trace.

## Updating the data

### Your data stays local

The repository contains the engine only. Everything `fetch_data.py`
downloads goes to `data/`, which is in `.gitignore` and is never committed:

| File | Contents |
|---|---|
| `data/bydel_prices.csv` | Average price/m² series per bydel (Nordvikbolig) |
| `data/ssb_oslo_index.csv` | SSB price index (macro benchmark) |
| `data/finn_listings.csv` | Snapshots of Oslo apartments for sale on FINN.no (`fetch_finn.py`) |
| `data/finn_details.csv` | Full public details of each FINN listing, one row per listing (`fetch_finn.py`) |
| `data/finn_noise.csv` | Road-noise level at each FINN apartment's address (`fetch_noise.py`) |
| `data/calibration_report.md` | Feature effects measured from the FINN data (`calibrate_finn.py`) |
| `data/bydel_prices_meta.json` | When each source was last fetched |

Results from `evaluate` and `project` are only printed, never saved. If you
save any to files, put them in `output/`, which is git-ignored too.

Until the first download, both commands stop with "No data yet … run
`python scripts/fetch_data.py`".

### Refreshing

```bash
python scripts/fetch_data.py
```

**Run by hand, at most once a month.** No cron, no scheduled task
provided, no polling — this is deliberate (see the legal constraints
below). Useful options:

- `--only "Bjerke"`: refresh a single bydel (quick tests)
- `--dry-run`: fetch and print without writing anything to disk
- `--skip-ssb`: do not refresh `data/ssb_oslo_index.csv`

**FINN.no listings** (optional, separate script, needs FINN's written
permission — see "Data sources"):

```bash
python scripts/fetch_finn.py                  # snapshot + details of new listings
python scripts/fetch_finn.py --no-details     # snapshot only, ~90 pages, ~7 minutes
python scripts/fetch_finn.py --only Bjerke --dry-run
python scripts/fetch_finn.py --refresh-details  # refetch details of every listing
```

Each run adds a dated snapshot to `data/finn_listings.csv` (earlier
snapshots are kept; re-running the same day replaces that day's, or only
that area's with `--only`). It then opens the page of every listing not yet
in `data/finn_details.csv` and stores its facts: floor, year built, BRA /
BRA-i / BRA-e / balcony area, rooms, bedrooms, energy label, shared debt
and assets, tax value, sale costs, monthly shared costs, plot, facilities,
property ID (municipality-gnr-bnr-snr), sold flag. Details are saved one
listing at a time, so an interrupted run resumes where it stopped. The first
run fetches every current listing (~2,000 pages, ~2¼ hours); later runs only
new listings (a few hundred a week, ~30–40 minutes).

Once the snapshot exists, `evaluate` adds a comparison with current asking
prices in the same bydel — see the example below. Run it at most once a
week; the owner's machine runs it from a weekly scheduled task (Saturday
07:31).

**Road noise at each FINN apartment** (optional, adds noise to the
calibration):

```bash
python scripts/fetch_noise.py             # only addresses not looked up yet
python scripts/fetch_noise.py --limit 20  # try it on a few first
```

It asks Statens vegvesen's public road-noise map for the noise level at
each FINN apartment's coordinates: one request per new address, one second
apart (the first run, ~1,600 addresses, takes about 35 minutes; later runs
only look up new listings). The answer is the Lden band in dB (55, 60, 65,
70, 75; 0 = below 55) and is kept in `data/finn_noise.csv`. Roads only, at
ground level around the building: it does not see trains, trams, which
side of the building the flat faces, or the floor.

First result (2026-12-06 snapshot, 1,725 apartments): 41% of the flats for
sale are at 55-64 dB and 17% at 65 dB or more. Compared with a quieter
flat in the same FINN area, they are asked about 1% less, which the data
cannot tell apart from zero (95% ranges: -3.2% … +0.5% and -3.7% … +1.6%;
even the 111 flats at 70 dB or more: -2.7% ± 3.9%). So `evaluate` has no
noise option: there is no measured effect to apply. Most likely the street
noise is already in the FINN area's price, and inside an area it matters
mainly through which side of the building the flat faces, which the map
cannot see. Re-run after more snapshots: with more data a small effect may
become visible.

**Calibrating the adjustments** from the FINN data (no network access,
reads the FINN CSVs only, plus `data/finn_noise.csv` if it exists):

```bash
python scripts/calibrate_finn.py
```

It fits a hedonic regression on the latest snapshot: log(total price per
m²) against FINN area (26 areas), log(m²), floor, year built, elevator,
balcony, view, parking, energy label, co-op vs freehold, a few FINN
tags and, if looked up, road noise (55-64 dB and 65 dB or more, against
below 55). Each coefficient is the effect of one feature compared with an
otherwise similar apartment in the same area, with a 95% range. It prints
the measured effects next to the current `config.yaml` values, a
suggested `adjustments:` block, how much of the price the model leaves
unexplained, how much of that is shared by flats on the same property
(the `same_property.shared_share` value), and a held-out prediction test; the report is also saved to
`data/calibration_report.md`. **It never edits `config.yaml`**: copy the
values you agree with by hand. Asking prices, not sale prices: the
*relative* effects are what is measured, the price *level* still comes
from the sold-price statistics. Re-run it after a few weekly snapshots.

The script fails *cleanly*, bydel by bydel: if the structure of a
Nordvikbolig page changes, that bydel is reported as an error (exit code 2)
and the others carry on — the existing CSV is never overwritten with
partial or corrupted data. As a last resort, you can always add or fix a
row by hand in `data/bydel_prices.csv` (simple format:
`bydel,year_month,price_per_sqm_avg,source`; the former column name
`price_per_sqm_median` is still accepted when reading).

## Model limitations

- **Most adjustments are measured, a few are still heuristics.** Floor,
  elevator, balcony, view, parking, new build and the size elasticity come
  from `scripts/calibrate_finn.py` (see "Where the numbers come from"
  above). Still heuristic: `renovated` and `old_no_renovation` (FINN has
  no renovation field), and the off-plan `new_build_premium`. The effects
  are measured on asking prices across Oslo and centred on Oslo-wide
  shares; a bydel's own mix can differ (Frogner has fewer new builds than
  Bjerke). Re-run the calibration after a few weekly snapshots and correct
  `config.yaml` as you use the tool — that is explicitly the spirit of the
  project.
- **What no adjustment covers.** The building itself, orientation and
  light, noise (road noise at the address was measured and showed no clear
  effect, see `fetch_noise.py` above; the side of the building is what
  counts and is not in any data), the view from that exact flat, condition, layout. Between
  apartments the model cannot tell apart, asking prices still spread
  about ±19%; that is where your own judgement on a viewing comes in.
- **A bydel is still a large area.** A premium micro-area inside a large,
  mixed bydel (e.g. Vinderen, an affluent residential area in Vestre Aker,
  which runs from Smestad to Holmenkollen) can deviate strongly from the
  average of the whole bydel — a +60-80% gap in that case does not
  necessarily mean the price is unreasonable, just that the "bydel"
  reference is too coarse for that specific address. No adjustment in
  `config.yaml` fixes this scale problem. `--address` helps when other
  flats on the same property are for sale; otherwise only a real local
  estimate (broker, eiendomsverdi.no) can.
- **Bydel series are quarterly, not monthly.** Nordvikbolig publishes one
  point every ~3 months per bydel (sales volume too low for a reliable
  monthly index at that scale). Only the Oslo-wide average (used as the
  fallback for "Sentrum") is monthly. The growth calculation in
  `project_growth.py` relies on the actual time elapsed between points, not
  a row count — so it stays correct despite the irregular spacing, but
  fewer points = less reliable (the standard error shown reflects this).
- **`Sentrum` has no data of its own.** Nordvikbolig does not break this
  bydel out individually (confirmed by listing the bydels available on the
  site). The `Sentrum` rows in the CSV use the Oslo-wide average as a proxy
  — `evaluate.py` shows an explicit warning every time this bydel is used.
- **`--elevator` does not check "building >3 floors".** The spec made the
  elevator bonus conditional on a building of more than 3 floors, but no
  CLI flag captures the building's total height. The measured effect is an
  average over all building heights, and small (+1.6%, not clearly
  different from zero).
- **Krogsveen is not scraped automatically** (see below). The cross-check
  was done only once, by hand, during development.
- **The typical sizes per bydel are a snapshot** (2023–2025 sales, fetched
  2026-12-06) and are not refreshed by `fetch_data.py`. They move slowly;
  update them in `config.yaml` once a year or so.
- **The SSB index (table 07221) is an index, not a NOK/m² price.** It is
  only used as a macro benchmark shown for information in `project`; it
  does not enter any calculation in `evaluate` or `project`.
- The `±10-15%` disclaimer is itself a rough estimate of the error margin,
  not a value measured on this particular dataset.

## Data sources (V1)

| Source | Role | Details |
|---|---|---|
| [Nordvikbolig](https://www.nordvikbolig.no/prisstatistikk/oslo-fylke/oslo) | Primary, scraped automatically | Average price/m² (`snittKvmPris`) per bydel + history. Data read from the JSON already embedded in each page (`__NEXT_DATA__`), no fragile table/chart parsing. |
| [Krogsveen](https://www.krogsveen.no/prisstatistikk/oslo-monthly) | Manual cross-check only | Oslo-wide figure checked by hand on 2026-08-19: identical to Nordvikbolig (100 590 NOK/m², -0.4%/yr, 953 sales/month) — consistent, both republish the same aggregated statistics (Eiendom Norge / Eiendomsverdi AS / Finn.no). No structured data found without running the interactive chart's JS → not added to the automatic scraping, to keep it simple and reliable. |
| [Oslo kommune statistics bank, table BOL018](https://statistikkbanken.oslo.kommune.no/statbank/pxweb/no/db1/db1__Boliger%20og%20byggevirksomhet__Boligpriser/ok-bol018.px/) | Typical apartment size per bydel (one-off) | Average size (and price/m²) of apartments sold per bydel and year. 2023–2025, sales-weighted, copied into `config.yaml`. The 2025 price/m² figures agree with Nordvikbolig to within ~2% (Grünerløkka 106 252 vs 108 128, Bjerke 86 345 vs 84 838), a useful cross-check. |
| [FINN.no](https://www.finn.no/realestate/homes/search.html) | Current asking prices, used with **written permission** | Oslo apartments for sale: asking price, total price incl. shared debt, size, owner type, elevator/balcony, coordinates. Optional; shown by `evaluate` as an extra comparison. See the notes below. |
| [Kartverket address API](https://ws.geonorge.no/adresser/v1/) | Address → property ID (matrikkel), flat numbers, coordinates, for `evaluate --address` | Open, no key. One request per `evaluate --address`. FINN listings already carry the same property ID (`cadastre` in `data/finn_details.csv`). |
| [Statens vegvesen, strategic road-noise map](https://www.vegvesen.no/fag/fokusomrade/klima-miljo-og-omgivelser/forurensning-fra-vei/stoy-fra-trafikk/stoykart-og-handlingsplaner/) | Road noise at each FINN address, for the calibration | Lden noise zones computed in 2021 (NorStøy, Cnossos), all main roads and, in Oslo, municipal roads with more than 500 vehicles a day. Open data (NLOD), public WMS `vegvesen.no/kart/ogc/norstoy_1_0/ows`, layer `Strategiskstoykart_lden`; `/kart/ogc` is not disallowed by vegvesen.no's robots.txt. One request per address, one second apart. |
| [SSB, table 07221](https://data.ssb.no/api/v0/no/table/07221) | Macro calibration, indicative | Price index (base 2015=100), Oslo med Bærum / Blokkleiligheter (apartment blocks), quarterly. Open API, no key. |

Notes on the sources:

- **Nordvikbolig extraction.** Data is read from
  `props.apolloState.ROOT_QUERY["priceStatistics(...)"].indexes` in the
  page's `__NEXT_DATA__` JSON, field `snittKvmPris` (average price per m²).
  `robots.txt` only disallows `*/dokument/*`; the `/prisstatistikk/` pages
  are allowed. 15 of the 16 bydels have their own page; Sentrum uses the
  Oslo-wide page (tagged `nordvikbolig_oslo_avg_fallback` in the CSV).
- **SSB filters.** region `001` (Oslo med Bærum), boligtype `03`
  (Blokkleiligheter), contents `Boligindeks`, last 14 published quarters.
- **BOL018 filters.** boligtype Blokkleilighet, 2023–2025, bydel codes 1–16
  and 100000 (Oslo). Sentrum has few apartment sales (121 over 3 years,
  avg 42 m²), so it uses the Oslo-wide 64.7 m² to match its Oslo-wide price
  fallback.

- **FINN.no — permission.** FINN.no's terms and robots.txt prohibit
  automated collection without its explicit written consent. The project
  owner obtained that consent by email for **personal, non-commercial use**:
  public listing facts only (no seller or agent contact details), data
  stored locally and never republished or redistributed, low request
  frequency with pauses. The permission is revocable. **If you use this
  code yourself, ask FINN.no for your own permission first.** Keep FINN's
  reply next to the data, e.g. `data/finn_permission.txt` (git-ignored).
- **FINN.no extraction.** Listings are read from the data the search page
  embeds for its own front end (React Router turbo-stream payload in
  `streamController.enqueue(...)`), one search per FINN area, 50 listings
  per page. Before **every** request (search or listing page) the script
  pauses for a duration picked at random from 3.0, 3.1 … 5.0 s
  (`delay_min_seconds` / `delay_max_seconds` / `delay_step_seconds`), and
  checks robots.txt. User-Agent: `oslo market price test and dev (v1) -
  approved`. After 10 failures in a row the run stops instead of insisting.
  Listing pages: only the facts listed above are read — never the seller or
  agent contact details, descriptions or images. FINN doesn't show final
  sale prices on its pages, only a "sold" flag. FINN's Oslo areas follow the pre-2004 bydel
  borders; `config.yaml` maps them to today's bydels (approximate at the
  edges). Helsfyr - Sinsen was split between four bydels and maps to none.
  New-build projects listed as a range of units are skipped.
- **FINN.no figures are asking prices**, not sale prices, compared as total
  price per m² (asking price + shared debt) so co-ops compare fairly with
  freehold apartments. They don't change the `evaluate` verdict.

Fetch dates for your own copy are in `data/bydel_prices_meta.json`.

### Legal constraints respected

- FINN.no (the national classifieds site) is used **only with its written
  permission**, within the limits it set (see above). No bypassing of
  paywalls on automated valuation sites.
- Other sources: only pages of **already-aggregated**, public statistics
  that their publishers chose to publish — never an individual transaction
  record.
- `robots.txt` checked **programmatically** before every request
  (`scripts/fetch_data.py::make_robot_parser`), not just documented.
- Identifiable User-Agent: `oslo-market-check-tool/1.0 (personal use)`;
  for FINN.no, `oslo market price test and dev (v1) - approved`.
- Low frequency: one request per target page, a pause between each, the
  whole script meant to run at most once a month, by hand.

## Out of scope for V1 (documented, not implemented)

- Kartverket/Ambita/Eiendomsverdi API integration (B2B access by
  application).
- Scraping any site with a paywall or restrictive terms of service without
  the publisher's written permission (FINN.no is used with it, see above).
- Web interface or dashboard.
- Automatic real-time data updates (cron, webhook...).
- Any ML model, or a regression that changes `config.yaml` by itself —
  `calibrate_finn.py` only reports, `config.yaml` stays hand-tuned.
- Automatic scraping of Krogsveen (manual cross-check only, see above).

## Deviations from the spec

Deliberate deviations, documented here rather than left silent:

1. **Automatic size adjustment added** (`adjustments.size_reference_sqm` /
   `size_elasticity` in `config.yaml`, see
   [Usage](#evaluate-an-existing-apartment)): the spec did not include it;
   added after real use where the missing size effect made the bydel-wide
   comparison even more misleading for a small unit. No dedicated CLI flag:
   since `--sqm` is already required, the adjustment is always applied
   rather than optional — unlike the qualitative factors, which all remain
   optional as requested. Heuristic, uncalibrated starting values (see
   [Model limitations](#model-limitations); the SSB lead not pursued is
   described in `config.yaml`).
2. **CLI flags added** (`--view`, formerly `--top-floor-view`,
   `--renovated`, `--parking`): without them, some rules in `config.yaml`
   could never be reached from the four flags named in the spec. Since the
   calibration, "renovated or built after 2015" is split into a measured
   `new_build` (2015 or later) and a heuristic `renovated`, the view rule
   applies on any floor (that is what the data measures), floor 4+ gets a
   measured `high_floor` bonus, and "no" answers move the reference too
   (centring, see "Where the numbers come from").
3. **`scripts/data_access.py` added**, outside the original file layout:
   loading of `config.yaml`/`bydel_prices.csv` and bydel name resolution,
   shared by `evaluate.py`, `project_growth.py` and `cli.py`. Avoids
   duplicating that logic in both business scripts.
4. **`data/ssb_oslo_index.csv` added** (downloaded, not committed): the spec asks to use the SSB API to
   "calibrate the Oslo-wide macro trend" but has no dedicated file in the
   layout. An index (base 2015) cannot share the NOK/m² schema of
   `bydel_prices.csv` without inventing an unmeasured price figure — stored
   separately rather than forced into the same file.
5. **Neutral verdict band** (`data.verdict_neutral_band_pct: 3` in
   `config.yaml`): showing a +0.1% gap as clearly "ABOVE" the market would
   be misleading for a tool that claims a ±10-15% error margin. Below this
   threshold, the verdict is "IN LINE WITH" rather than ABOVE/BELOW.
6. **Quarterly, not monthly, granularity at bydel level** — not a choice
   but a constraint of the real source (see
   [Model limitations](#model-limitations)). The growth calculation is
   designed to stay correct despite this.
7. **Off-plan output split into resale and fair off-plan price.** The spec
   applied a flat discount to the resale projection; but the data is resale
   and new builds usually sell at a premium, so a discount alone made most
   new builds look overpriced. `on_plan.new_build_premium` was added, and
   `discount_default` was renamed `off_plan_risk_discount` (the old name is
   still read).
8. **Per-bydel neutral size** for the size adjustment, from Oslo kommune
   data, instead of one Oslo-wide value.
9. **Average, not median.** The spec talks about a median price/m², but the
   source publishes an average (`snittKvmPris`); the labels and the CSV
   column (`price_per_sqm_avg`) say so.

Everything else (file layout, CSV schema, adjustment formulas, output
structure, disclaimer, out-of-scope items) follows the spec as written.

10. **FINN.no added as a source, with written permission.** The spec ruled
    out the national classifieds site because of its terms of service.
    FINN.no has since granted written permission for personal,
    non-commercial use (see "Data sources"), so `scripts/fetch_finn.py`
    collects current asking prices and `evaluate` shows them as an extra
    comparison. The static guard test still forbids paywalled valuation
    sites, and allows a FINN address only in `scripts/fetch_finn.py`.
11. **Hedonic regression added, as a report.** The spec kept the model
    heuristic. `scripts/calibrate_finn.py` measures the adjustments from the
    FINN data (needs `numpy`) but only suggests values: `evaluate` still
    uses `config.yaml` exactly as written.
12. **`--address` added: same-property comparison.** The spec works at
    bydel level only. An optional address now lets `evaluate` compare with
    the flats for sale on the same property (matrikkel ID from Kartverket's
    open address API, matched to the property ID FINN already gives), and
    move the reference by part of their gap. Without `--address`, nothing
    changes and no network is used.

## Project structure

```
oslo-market-check/
├── data/                       # git-ignored, created by scripts/fetch_data.py
│   ├── bydel_prices.csv        # average price/m² series per bydel (16 bydels)
│   ├── finn_listings.csv       # FINN.no snapshots (scripts/fetch_finn.py)
│   ├── finn_details.csv        # FINN.no listing details, one row per listing
│   ├── finn_noise.csv          # road noise per FINN address (scripts/fetch_noise.py)
│   ├── bydel_prices_meta.json  # when each source was last fetched
│   └── ssb_oslo_index.csv      # SSB index (macro benchmark, beyond the original spec — see above)
├── scripts/
│   ├── data_access.py          # config/CSV loading, bydel resolution (beyond the original spec)
│   ├── fetch_data.py           # manual data refresh
│   ├── fetch_finn.py           # FINN.no snapshot (with FINN's permission)
│   ├── finn_reference.py       # compare with current FINN asking prices
│   ├── same_property.py        # evaluate --address: flats for sale on the same property
│   ├── fetch_noise.py          # road noise per FINN address (public noise map)
│   ├── calibrate_finn.py       # measure the adjustments from FINN data
│   ├── evaluate.py             # scoring logic
│   └── project_growth.py       # trend projection
├── tests/
│   ├── fixtures/               # synthetic test data (not real market data)
│   ├── conftest.py             # points the tests at tests/fixtures/
│   ├── test_evaluate.py
│   ├── test_project_growth.py
│   ├── test_finn.py
│   ├── test_calibrate.py
│   ├── test_fetch_noise.py
│   ├── test_same_property.py
│   └── test_cli.py             # end-to-end integration tests (beyond the original spec)
├── .gitignore                  # ignores data/ and output/
├── cli.py                      # entry point
├── config.yaml                 # all tunable parameters
├── requirements.txt
└── README.md
```

# Maturity Wall Live

A free, daily-updated map of commercial real estate (CRE) stress in every US county.
The website lives in `site/` and is published to GitHub Pages after every data refresh.

## Data engine

This repo downloads free public data on US commercial real estate (CRE) stress, cleans it,
matches everything to counties, and writes map-ready files. A GitHub Action runs it every
weekday morning, so the data stays current without anyone touching it.

## What it collects

| Layer | Source | What it tells a REPE fund | Refresh |
|---|---|---|---|
| CMBS loans | SEC EDGAR, Form ABS-EE Exhibit 102 | Every loan in public CMBS deals: balance, property type, maturity, DSCR, occupancy, late payments, special servicing, workouts, top tenants | New filings most business days |
| Watchlist proxy | Derived from CMBS fields | Flags modeled on servicer watchlist triggers: DSCR under 1.10, occupancy under 80% or down 20%, big tenant lease ending within 12 months, maturity within 6 months, servicer advances, late payment, modification | With CMBS |
| Bank CRE pressure | FDIC call reports + Summary of Deposits | Local banks' CRE concentration vs capital (300% regulator flag), past-due and nonaccrual rates, CRE growth, spread over counties by branch deposits (an estimate) | Quarterly |
| Housing supply | Census Building Permits Survey | Apartment (5+ unit) and total units permitted, last 12 months vs the 12 before | Monthly |
| Jobs | BLS QCEW | Total, office-using, warehousing, retail, hotel, health care jobs and wages, year-over-year | Quarterly (about 5 months behind) |
| Commercial construction | BLS QCEW, NAICS 2362 | Nonresidential building construction jobs, the best free county proxy for office/retail/industrial building activity | Quarterly |
| Unemployment | BLS LAUS | County unemployment rate and change vs a year ago | Monthly |
| Population | Census population estimates | Growth and domestic migration | Yearly |
| Small-business CRE loans | SBA 504 loan file | Active owner-occupied CRE loans and charge-offs by county | Quarterly |
| Climate and insurance risk | FEMA National Risk Index | Natural hazard risk score and expected annual building losses | Static |

## County stress score (`engine/score.py`)

Every county gets a 0-100 score: the share of US counties it is more stressed than. Bands: Low (under 40),
Elevated (40-70), High (70-90), Severe (top 10%). It blends three pillars, each a weighted average of
percentile ranks:

| Pillar | Weight | Measures |
|---|---|---|
| Loan risk | 50% | CMBS balance distressed (special servicing, 30+ days late, foreclosure/REO, matured unpaid); due within 24 months; due within 24 months with DSCR under 1.25 or occupancy under 80%; DSCR under 1.0; watchlist triggers; occupancy lost since issue. Fannie Mae apartment county totals (seriously delinquent, DSCR under 1.0, due in 24 months) blend in by balance. |
| Bank stress | 25% | Local banks' CRE loans to capital, deposits at banks over the 300% CRE and 100% construction flags, CRE noncurrent and past-due rates |
| Supply vs demand | 25% | Job growth, office-using job growth, change in unemployment, apartment permits per 1,000 residents and per net new job, population growth, domestic migration |

Small samples are pulled toward the national value (credibility weighting by loan count, population or
deposits) and ranked against well-measured counties, so one bad loan cannot top the list. Counties with no
tracked loans get a neutral loan pillar. Each county also gets its top three "drivers" in plain English.

## Website (`site/`, `engine/site.py`)

A static page (D3, no build step): shaded county map with layers (overall score, each pillar, CMBS distress,
CMBS maturities, Fannie DSCR), property-type filters, state zoom, county search, a most-stressed list and a
"new this week" loan event feed. Clicking a county opens its maturity wall, riskiest properties, Fannie
apartment totals, bank stress, supply vs jobs and trend. Every county has a shareable link (`#48453`).

`python -m engine.site --out _site` assembles the page and its data. The **Publish website** workflow runs
it after each **Update data** run and deploys to GitHub Pages. Map geometry (`site/geo/us.topo.json`) comes
from Census 2024 cartographic boundaries via the **Build map geometry** workflow.

## Output files (`data/output/`)

* `county_metrics.json`: one entry per county (FIPS code), grouped by layer. This is what the map loads.
* `county_metrics.csv`: same data as one flat table, for spreadsheets.
* `top_loans.json`: per county, up to 15 CMBS properties with warning signs (each with plain-English flags, worst first) plus the 8 biggest healthy-looking loans due within 24 months.
* `manifest.json`: as-of dates, coverage and any errors for every source.
* `cmbs_unmatched.csv`: CMBS properties the engine could not place in a county (to fix by hand).
* `cmbs_county_detail.json`: per county maturity wall by year, balance by property type, occupancy and DSCR at issue vs now.
* `events.json`: loan events found by comparing each filing with the last one (special servicing transfers,
  new delinquencies, foreclosures, maturity defaults, cures, new deals), kept 120 days.
* `summary.json`: national headline numbers.
* `data/history/*.csv`: weekly score and CMBS distress history per county.

The full property-level CMBS file is too big for git and is attached to the **Latest data** release.

## How county matching works

* CMBS: the county name in the filing plus the state, matched to the Census county list
  (handles "Saint/St.", "Miami Dade", parishes, Virginia independent cities, NYC boroughs).
  If that fails, the property ZIP code is used (Census ZIP-to-county file). Connecticut is mapped
  to its new planning regions.
* FDIC, Census, BLS and FEMA files already carry FIPS codes.

## Known limits

* CMBS covers only SEC-registered deals from late 2016 on. Private (144A) single-borrower
  deals, CRE CLOs, bank loans, life company and debt fund loans are not public loan by loan.
* CMBS financials (DSCR, NOI) are often 6 to 18 months old; `financials_age_months` shows how old.
* Bank data is spread to counties by deposits, so it is an estimate, and giant national banks
  are shown separately ("all banks") from local banks under $100B.
* Census permits are residential only. Nonresidential construction jobs stand in for commercial building activity.
* Fannie Mae multifamily data appears only as county totals (`data/agency/fannie_county.csv`, counties with fewer than 3 active loans suppressed), built privately from Fannie Mae's Multifamily Loan Performance Data. No loan-level Fannie rows are in this repo.

## Running it

Everything runs on GitHub. To run it by hand: Actions tab, **Update data**, **Run workflow**
(tick "force" to refresh every source). Set a repository variable `CONTACT_EMAIL`
(Settings, Secrets and variables, Actions, Variables): the SEC asks automated downloaders to
identify themselves with a contact address.

For developers: `pip install -r requirements.txt`, then `python -m engine --help`. Tests: `pytest`.

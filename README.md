# Maturity Wall Live: data engine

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

## Output files (`data/output/`)

* `county_metrics.json`: one entry per county (FIPS code), grouped by layer. This is what the map loads.
* `county_metrics.csv`: same data as one flat table, for spreadsheets.
* `top_loans.json`: the 15 most stressed CMBS properties in each county, for the click-through panel.
* `manifest.json`: as-of dates, coverage and any errors for every source.
* `cmbs_unmatched.csv`: CMBS properties the engine could not place in a county (to fix by hand).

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
* Fannie Mae's multifamily loan data is not included: its terms bar republishing without written consent.

## Running it

Everything runs on GitHub. To run it by hand: Actions tab, **Update data**, **Run workflow**
(tick "force" to refresh every source). Set a repository variable `CONTACT_EMAIL`
(Settings, Secrets and variables, Actions, Variables): the SEC asks automated downloaders to
identify themselves with a contact address.

For developers: `pip install -r requirements.txt`, then `python -m engine --help`. Tests: `pytest`.

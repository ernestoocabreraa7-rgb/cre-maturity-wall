"""Extra free county-level sources that fill gaps in the core three layers.

* population  - Census county population estimates (annual): growth and domestic migration.
* sba504      - SBA 504 loans (loan-level, public FOIA file). 504 loans finance owner-occupied
                commercial buildings for small businesses, so they are the only free loan-level
                window into small-balance CRE outside CMBS. Gives active loans and charge-offs by county.
* nri         - FEMA National Risk Index: natural hazard risk and expected annual building loss,
                a driver of insurance costs.
"""
from __future__ import annotations

import io
import zipfile
from datetime import date

import numpy as np
import pandas as pd

from ..common import CACHE, DATA, Http, log, write_csv, write_json

OUT = DATA / "extras"


# ---------------------------------------------------------------- population

POP_URL = "https://www2.census.gov/programs-surveys/popest/datasets/2020-{v}/counties/totals/co-est{v}-alldata.csv"


def run_population(http: Http, today: date) -> dict:
    for v in range(today.year, today.year - 4, -1):
        path = CACHE / "population" / f"co-est{v}.csv"
        p = http.cached(POP_URL.format(v=v), path, ok404=True)
        if p is None:
            continue
        df = pd.read_csv(p, dtype=str, encoding="latin-1")
        df = df[df["SUMLEV"] == "050"]
        fips = df["STATE"].str.zfill(2) + df["COUNTY"].str.zfill(3)
        n = lambda c: pd.to_numeric(df.get(c), errors="coerce")
        pop, pop1 = n(f"POPESTIMATE{v}"), n(f"POPESTIMATE{v - 1}")
        out = pd.DataFrame({
            "fips": fips,
            "population": pop,
            "pop_growth_1y_pct": (pop / pop1 - 1) * 100,
            "pop_growth_since_2020_pct": (pop / n("ESTIMATESBASE2020") - 1) * 100,
            "domestic_migration_1y": n(f"DOMESTICMIG{v}"),
            "domestic_migration_rate": n(f"RDOMESTICMIG{v}"),
        })
        write_csv(out, OUT / "county_population.csv")
        meta = {"vintage": v, "counties": int(len(out))}
        write_json(OUT / "population_meta.json", meta)
        return meta
    raise RuntimeError("no population estimates file found")


# ---------------------------------------------------------------- SBA 504

SBA_PKGS = [
    "https://data.sba.gov/api/3/action/package_show?id=0ff8e8e9-b967-4f4e-987c-6ac78c575087",
    "https://data.sba.gov/api/3/action/package_show?id=7-a-504-foia",
]
SBA_PAGES = [
    # Resource pages of the "FOIA - 504 (FY2010-Present)" file (updated in place each quarter).
    "https://data.sba.gov/en/dataset/7-a-504-foia/resource/4ad7f0f1-9da6-4d90-8bdb-89a6f821a1a9",
    "https://web.data.sba.gov/en/dataset/7-a-504-foia/resource/10ccbf6e-4c31-4ae4-b155-852cf20b2468",
    "https://data.sba.gov/dataset/7-a-504-foia",
    "https://data.sba.gov/en/dataset/7-a-504-foia",
]


def _sba_504_url(http: Http) -> tuple[str, str]:
    """Find the newest 'FOIA - 504 (FY2010-Present)' CSV: CKAN API first, dataset web page as fallback."""
    import re
    for u in SBA_PKGS:
        try:
            probe = http.s.get(u, timeout=60)
            log.info("SBA probe %s -> HTTP %s", u, probe.status_code)
            pkg = probe.json() if probe.ok else None
        except Exception as e:
            log.warning("SBA package API %s failed: %s", u, e)
            continue
        if not pkg:
            continue
        res = [r for r in pkg["result"]["resources"]
               if "504" in r.get("name", "") and "2010" in r.get("name", "") and r.get("url", "").endswith(".csv")]
        if res:
            res.sort(key=lambda r: r.get("name", ""))
            return res[-1]["url"], res[-1]["name"]
    for u in SBA_PAGES:
        r = http.get(u, ok404=True)
        if r is None:
            continue
        links = [l for l in re.findall(r'href="([^"]+?\.csv)"', r.text, flags=re.I)
                 if "504" in l and "2010" in l.lower()]
        log.info("SBA page %s: %d candidate links", u, len(links))
        if links:
            url = sorted(set(links))[-1]
            if url.startswith("/"):
                url = "https://data.sba.gov" + url
            return url, url.rsplit("/", 1)[-1]
    raise RuntimeError("SBA 504 FY2010-present file not found")


def _col(df: pd.DataFrame, *names):
    low = {c.lower(): c for c in df.columns}
    for n in names:
        if n.lower() in low:
            return df[low[n.lower()]]
    return pd.Series([None] * len(df), index=df.index)


def run_sba504(http: Http, matcher, today: date) -> dict:
    url, name = _sba_504_url(http)
    path = CACHE / "sba" / url.rsplit("/", 1)[-1]
    http.cached(url, path)
    df = pd.read_csv(path, dtype=str, encoding="latin-1", low_memory=False)
    county, state = _col(df, "ProjectCounty"), _col(df, "ProjectState", "BorrState")
    zips, city = _col(df, "BorrZip"), _col(df, "BorrCity")
    res_m = [matcher.match(c, s, z, ci) for c, s, z, ci in zip(county, state, zips, city)]
    df["fips"] = [r[0] for r in res_m]
    amt = pd.to_numeric(_col(df, "GrossApproval"), errors="coerce")
    status = _col(df, "LoanStatus").fillna("").str.upper().str.strip()
    co_date = pd.to_datetime(_col(df, "ChargeOffDate"), errors="coerce")
    co_amt = pd.to_numeric(_col(df, "GrossChargeOffAmount"), errors="coerce").fillna(0)
    approval = pd.to_datetime(_col(df, "ApprovalDate"), errors="coerce")
    recent_cut = pd.Timestamp(today) - pd.DateOffset(months=24)
    d = pd.DataFrame({
        "fips": df["fips"], "amt": amt,
        # Active loans are reported with status EXEMPT (status withheld); COMMIT = approved, not yet funded.
        "active": status.isin(["EXEMPT", "COMMIT"]),
        "chargedoff": status.eq("CHGOFF"),
        "funded": ~status.isin(["CANCLD", "COMMIT", ""]),
        "co_recent": co_date >= recent_cut,
        "co_amt": co_amt,
        "approved_recent": approval >= recent_cut,
    }).dropna(subset=["fips"])
    g = d.groupby("fips")
    out = pd.DataFrame({
        "sba504_active_loans": g["active"].sum(),
        "sba504_active_amount": d[d["active"]].groupby("fips")["amt"].sum(),
        "sba504_loans_since_2010": g["funded"].sum(),
        "sba504_chargeoff_rate": g["chargedoff"].sum() / g["funded"].sum().replace(0, np.nan),
        "sba504_chargeoffs_24m": g["co_recent"].sum(),
        "sba504_chargeoff_amount_24m": d[d["co_recent"]].groupby("fips")["co_amt"].sum(),
        "sba504_new_loans_24m": g["approved_recent"].sum(),
    }).fillna({"sba504_active_amount": 0, "sba504_chargeoff_amount_24m": 0}).reset_index()
    write_csv(out, OUT / "county_sba504.csv")
    meta = {"file": name, "rows": int(len(df)), "matched_rows": int(d.shape[0]), "counties": int(len(out))}
    write_json(OUT / "sba504_meta.json", meta)
    return meta


# ---------------------------------------------------------------- FEMA NRI

NRI_URL = "https://hazards.fema.gov/nri/Content/StaticDocuments/DataDownload//NRI_Table_Counties/NRI_Table_Counties.zip"
NRI_COLS = {"RISK_SCORE": "nri_risk_score", "RISK_RATNG": "nri_risk_rating", "EAL_VALB": "nri_expected_loss_buildings",
            "EAL_SCORE": "nri_expected_loss_score", "HRCN_RISKS": "nri_hurricane_score",
            "WFIR_RISKS": "nri_wildfire_score", "CFLD_RISKS": "nri_coastal_flood_score",
            "RFLD_RISKS": "nri_river_flood_score", "ERQK_RISKS": "nri_earthquake_score"}


NRI_FEATURES = ("https://services.arcgis.com/XG15cJAlne2vxtgt/arcgis/rest/services/"
                "National_Risk_Index_Counties/FeatureServer/0/query")


def _nri_from_arcgis(http: Http) -> pd.DataFrame:
    """FEMA's own ArcGIS feature service for NRI counties (the old zip link now redirects)."""
    rows, offset = [], 0
    while True:
        js = http.json(NRI_FEATURES, params={"where": "1=1", "outFields": "*", "returnGeometry": "false",
                                             "f": "json", "resultOffset": offset, "resultRecordCount": 1000})
        feats = js.get("features", [])
        rows.extend(f["attributes"] for f in feats)
        if not feats or not js.get("exceededTransferLimit"):
            break
        offset += len(feats)
    df = pd.DataFrame(rows)
    df.columns = [c.upper() for c in df.columns]
    return df.astype(str).replace({"None": None, "nan": None})


def run_nri(http: Http) -> dict:
    try:
        df = _nri_from_arcgis(http)
        name = "arcgis:National_Risk_Index_Counties"
    except Exception as e:
        log.warning("NRI feature service failed (%s), trying zip", e)
        path = CACHE / "nri" / "NRI_Table_Counties.zip"
        http.cached(NRI_URL, path, max_age_hours=24 * 30)
        zf = zipfile.ZipFile(path)
        name = [n for n in zf.namelist() if n.lower().endswith(".csv") and "count" in n.lower()][0]
        df = pd.read_csv(zf.open(name), dtype=str, encoding="latin-1")
    out = pd.DataFrame({"fips": df["STCOFIPS"].str.zfill(5)})
    for src, dst in NRI_COLS.items():
        if src in df:
            out[dst] = df[src] if dst.endswith("rating") else pd.to_numeric(df[src], errors="coerce")
    write_csv(out, OUT / "county_nri.csv")
    meta = {"file": name, "counties": int(len(out))}
    write_json(OUT / "nri_meta.json", meta)
    return meta

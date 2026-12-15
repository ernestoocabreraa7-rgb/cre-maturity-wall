"""Bank CRE pressure from the FDIC BankFind API (call reports + Summary of Deposits).

Call reports give each bank's CRE loans (construction, multifamily, non-farm non-residential)
with 30-89 days past due, 90+ past due and nonaccrual amounts. Call reports do not say where
the loans are, so each bank is spread across counties by its share of branch deposits (SOD).
That is an estimate. It is meaningful for community and regional banks, whose lending is
local, and much less so for the giant national banks; county metrics are therefore given for
banks under $100B in assets ("local banks"), with all-bank versions alongside.

Amounts are in $ thousands, as FDIC reports them.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..common import DATA, Http, log, write_csv, write_json

API = "https://api.fdic.gov/banks"
OUT = DATA / "fdic"
BIG_BANK_ASSETS = 100_000_000  # $100B, in $ thousands

FIN_FIELDS = [
    "CERT", "NAME", "CITY", "STALP", "REPDTE", "ASSET", "DEP", "EQTOT", "RBCT1J", "LNATRES", "LNLSGR",
    "LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW", "LNRENROT",
    "P3RECONS", "P9RECONS", "NARECONS", "P3REMULT", "P9REMULT", "NAREMULT",
    "P3RENROW", "P9RENROW", "NARENROW", "P3RENROT", "P9RENROT", "NARENROT",
    "NTRECONS", "NTREMULT", "NTRENRES",
]
PRIOR_FIELDS = ["CERT", "REPDTE", "LNRECONS", "LNREMULT", "LNRENRES", "LNRENROW", "LNRENROT"]


def fetch_all(http: Http, endpoint: str, filters: str, fields: list[str], page: int = 10000) -> pd.DataFrame:
    rows, offset = [], 0
    while True:
        url = f"{API}/{endpoint}"
        params = {"filters": filters, "fields": ",".join(fields), "limit": page, "offset": offset,
                  "format": "json"}
        js = http.json(url, params=params)
        batch = [d["data"] for d in js.get("data", [])]
        rows.extend(batch)
        total = js.get("meta", {}).get("total", 0)
        offset += page
        if not batch or offset >= total:
            break
    df = pd.DataFrame(rows)
    for f in fields:
        if f not in df:
            df[f] = np.nan
    return df


def latest_value(http: Http, endpoint: str, field: str) -> str:
    js = http.json(f"{API}/{endpoint}", params={"fields": field, "sort_by": field, "sort_order": "DESC",
                                                 "limit": 1, "format": "json"})
    return str(js["data"][0]["data"][field])


def bank_metrics(fin: pd.DataFrame, prior: pd.DataFrame | None = None) -> pd.DataFrame:
    f = fin.copy()
    num = [c for c in FIN_FIELDS if c not in ("CERT", "NAME", "CITY", "STALP", "REPDTE")]
    for c in num:
        f[c] = pd.to_numeric(f[c], errors="coerce")
    z = lambda c: f[c].fillna(0)
    nonowner_nres = f["LNRENROT"].where(f["LNRENROT"].notna(), f["LNRENRES"] - f["LNRENROW"].fillna(0))
    f["cre_total"] = z("LNRECONS") + z("LNREMULT") + z("LNRENRES")
    f["cre_nonowner"] = z("LNRECONS") + z("LNREMULT") + nonowner_nres.fillna(0)
    f["cre_pastdue_30_89"] = sum(z(c) for c in ("P3RECONS", "P3REMULT", "P3RENROW", "P3RENROT"))
    f["cre_noncurrent"] = sum(z(c) for c in ("P9RECONS", "P9REMULT", "P9RENROW", "P9RENROT",
                                              "NARECONS", "NAREMULT", "NARENROW", "NARENROT"))
    f["cre_chargeoffs_ytd"] = z("NTRECONS") + z("NTREMULT") + z("NTRENRES")
    capital = (f["RBCT1J"] + f["LNATRES"].fillna(0)).where(f["RBCT1J"] > 0, f["EQTOT"])
    f["capital"] = capital
    f["cre_conc_pct"] = (f["cre_nonowner"] / capital * 100).where(capital > 0)
    f["constr_conc_pct"] = (f["LNRECONS"] / capital * 100).where(capital > 0)
    f["cre_noncurrent_rate"] = (f["cre_noncurrent"] / f["cre_total"]).where(f["cre_total"] > 0)
    f["cre_pastdue_rate"] = (f["cre_pastdue_30_89"] / f["cre_total"]).where(f["cre_total"] > 0)
    f["cre_share_of_loans"] = (f["cre_total"] / f["LNLSGR"]).where(f["LNLSGR"] > 0)
    # Regulators' guidance flags: CRE >= 300% of capital, construction >= 100% of capital.
    f["flag_cre_300"] = f["cre_conc_pct"] >= 300
    f["flag_constr_100"] = f["constr_conc_pct"] >= 100
    f["big_bank"] = f["ASSET"] >= BIG_BANK_ASSETS
    if prior is not None and len(prior):
        p = prior.copy()
        for c in PRIOR_FIELDS[2:]:
            p[c] = pd.to_numeric(p[c], errors="coerce")
        pn = p["LNRENROT"].where(p["LNRENROT"].notna(), p["LNRENRES"] - p["LNRENROW"].fillna(0))
        p["cre_nonowner_prior"] = p["LNRECONS"].fillna(0) + p["LNREMULT"].fillna(0) + pn.fillna(0)
        f = f.merge(p[["CERT", "cre_nonowner_prior"]], on="CERT", how="left")
        f["cre_growth_yoy"] = (f["cre_nonowner"] / f["cre_nonowner_prior"] - 1).where(f["cre_nonowner_prior"] > 0)
    else:
        f["cre_growth_yoy"] = np.nan
    return f


def allocate(banks: pd.DataFrame, sod: pd.DataFrame) -> pd.DataFrame:
    """County-level estimates: spread each bank by its deposit share per county."""
    s = sod.copy()
    s["fips"] = pd.to_numeric(s["STCNTYBR"], errors="coerce").dropna().astype(int).astype(str).str.zfill(5)
    s = s.dropna(subset=["fips"])
    s["dep"] = pd.to_numeric(s["DEPSUMBR"], errors="coerce").fillna(0)
    s = s.groupby(["CERT", "fips"], as_index=False)["dep"].sum()
    s["CERT"] = s["CERT"].astype(str)
    tot = s.groupby("CERT")["dep"].transform("sum")
    s["share"] = (s["dep"] / tot).where(tot > 0, 0)

    b = banks.copy()
    b["CERT"] = b["CERT"].astype(str)
    cols = ["cre_total", "cre_nonowner", "cre_noncurrent", "cre_pastdue_30_89", "cre_conc_pct",
            "flag_cre_300", "flag_constr_100", "big_bank", "cre_nonowner_prior"]
    cols = [c for c in cols if c in b]
    m = s.merge(b[["CERT"] + cols], on="CERT", how="inner")
    for c in ("cre_total", "cre_nonowner", "cre_noncurrent", "cre_pastdue_30_89", "cre_nonowner_prior"):
        if c in m:
            m[c + "_alloc"] = m[c] * m["share"]

    def agg(g: pd.DataFrame) -> pd.Series:
        dep = g["dep"].sum()
        cre = g["cre_total_alloc"].sum()
        prior = g["cre_nonowner_prior_alloc"].sum() if "cre_nonowner_prior_alloc" in g else np.nan
        return pd.Series({
            "banks": g["CERT"].nunique(),
            "deposits_k": dep,
            "cre_alloc_k": cre,
            "cre_nonowner_alloc_k": g["cre_nonowner_alloc"].sum(),
            "cre_noncurrent_rate": g["cre_noncurrent_alloc"].sum() / cre if cre > 0 else np.nan,
            "cre_pastdue_rate": g["cre_pastdue_30_89_alloc"].sum() / cre if cre > 0 else np.nan,
            "wavg_cre_conc_pct": np.average(g["cre_conc_pct"].fillna(0), weights=g["dep"]) if dep > 0 else np.nan,
            "dep_share_cre_300": g.loc[g["flag_cre_300"].fillna(False).astype(bool), "dep"].sum() / dep if dep > 0 else np.nan,
            "dep_share_constr_100": g.loc[g["flag_constr_100"].fillna(False).astype(bool), "dep"].sum() / dep if dep > 0 else np.nan,
            "banks_cre_300": int(g.loc[g["flag_cre_300"].fillna(False).astype(bool), "CERT"].nunique()),
            "cre_growth_yoy": g["cre_nonowner_alloc"].sum() / prior - 1 if prior and prior > 0 else np.nan,
        })

    local = m[~m["big_bank"].fillna(False).astype(bool)]
    a_all = m.groupby("fips").apply(agg, include_groups=False).add_prefix("bank_all_")
    a_loc = local.groupby("fips").apply(agg, include_groups=False).add_prefix("bank_local_")
    out = a_loc.join(a_all, how="outer").reset_index()
    dep_all = m.groupby("fips")["dep"].sum()
    dep_loc = local.groupby("fips")["dep"].sum()
    out["bank_local_deposit_share"] = out["fips"].map((dep_loc / dep_all).fillna(0))
    return out


def run(http: Http | None = None) -> dict:
    http = http or Http(min_interval=0.2)
    repdte = latest_value(http, "financials", "REPDTE")
    prior_dte = str(int(repdte) - 10000)
    log.info("FDIC call report date %s (prior %s)", repdte, prior_dte)
    fin = fetch_all(http, "financials", f"REPDTE:{repdte}", FIN_FIELDS)
    prior = fetch_all(http, "financials", f"REPDTE:{prior_dte}", PRIOR_FIELDS)
    banks = bank_metrics(fin, prior)
    year = latest_value(http, "sod", "YEAR")
    sod = fetch_all(http, "sod", f"YEAR:{year}", ["CERT", "STCNTYBR", "DEPSUMBR", "YEAR"])
    log.info("FDIC: %d banks, %d SOD branches (year %s)", len(banks), len(sod), year)
    county = allocate(banks, sod)
    keep = ["CERT", "NAME", "CITY", "STALP", "REPDTE", "ASSET", "DEP", "capital", "cre_total", "cre_nonowner",
            "cre_conc_pct", "constr_conc_pct", "cre_noncurrent_rate", "cre_pastdue_rate", "cre_chargeoffs_ytd",
            "cre_share_of_loans", "cre_growth_yoy", "flag_cre_300", "flag_constr_100", "big_bank"]
    write_csv(banks[keep].sort_values("cre_conc_pct", ascending=False), OUT / "banks_latest.csv")
    write_csv(county, OUT / "county_bank_pressure.csv")
    meta = {"call_report_date": repdte, "sod_year": year, "banks": int(len(banks)), "counties": int(len(county))}
    write_json(OUT / "meta.json", meta)
    return meta

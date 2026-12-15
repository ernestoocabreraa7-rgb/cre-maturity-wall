"""Demand side: BLS QCEW county jobs by industry (quarterly) and BLS LAUS county unemployment (monthly).

QCEW industry slices chosen for CRE demand:
  total jobs; office-using jobs (information + financial activities + professional & business
  services); warehousing (industrial demand); retail trade; accommodation (hotels); health care;
  and nonresidential building construction (NAICS 2362), a free county-level proxy for
  commercial construction activity, which has no free county permit data.
"""
from __future__ import annotations

import io
from datetime import date

import numpy as np
import pandas as pd

from ..common import CACHE, DATA, Http, log, write_csv, write_json

QCEW = "https://data.bls.gov/cew/data/api/{y}/{q}/industry/{ind}.csv"
LAUS = "https://www.bls.gov/web/metro/laucntycur14.zip"  # zip holding a .txt or .xlsx
OUT = DATA / "jobs"

# (industry_code, own_code, short name)
SLICES = [
    ("10", "0", "total"),
    ("1022", "5", "information"),
    ("1023", "5", "financial"),
    ("1024", "5", "prof_business"),
    ("493", "5", "warehousing"),
    ("44_45", "5", "retail"),  # the API writes hyphenated sector codes with "_"
    ("721", "5", "accommodation"),
    ("62", "5", "health_care"),
    ("2362", "5", "nonres_construction"),
]
OFFICE = ["information", "financial", "prof_business"]

# BLS rejects requests without a browser-like agent string.
BLS_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; CRE-Maturity-Wall research)"}


def latest_qcew_quarter(http: Http, today: date) -> tuple[int, int]:
    y, q = today.year, (today.month - 1) // 3 + 1
    for _ in range(8):
        r = http.get(QCEW.format(y=y, q=q, ind="10"), ok404=True)
        if r is not None and len(r.content) > 1000:
            return y, q
        y, q = (y - 1, 4) if q == 1 else (y, q - 1)
    raise RuntimeError("no QCEW quarter found")


def parse_qcew(raw: bytes, own: str) -> pd.DataFrame:
    df = pd.read_csv(io.BytesIO(raw), dtype=str)
    df = df[df["own_code"] == own]
    df = df[df["area_fips"].str.fullmatch(r"\d{5}") & ~df["area_fips"].str.endswith("000")
            & ~df["area_fips"].str.endswith("999")]
    out = pd.DataFrame({"fips": df["area_fips"]})
    for c in ("month3_emplvl", "avg_wkly_wage", "oty_month3_emplvl_chg", "oty_month3_emplvl_pct_chg",
              "qtrly_estabs"):
        out[c] = pd.to_numeric(df[c], errors="coerce") if c in df else np.nan
    # Suppressed cells come through as zeros with disclosure code "N".
    if "disclosure_code" in df:
        sup = df["disclosure_code"].fillna("").str.strip().eq("N").values
        out.loc[sup, ["month3_emplvl", "avg_wkly_wage", "oty_month3_emplvl_chg", "oty_month3_emplvl_pct_chg"]] = np.nan
    return out


def run_qcew(http: Http, today: date) -> dict:
    y, q = latest_qcew_quarter(http, today)
    merged = None
    for ind, own, name in SLICES:
        path = CACHE / "qcew" / f"{y}q{q}_{ind}.csv"
        try:
            http.cached(QCEW.format(y=y, q=q, ind=ind), path)
        except Exception as e:  # one missing slice should not sink the rest
            log.warning("QCEW slice %s failed: %s", ind, e)
            continue
        d = parse_qcew(path.read_bytes(), own).set_index("fips")
        d = d.rename(columns={"month3_emplvl": f"jobs_{name}", "avg_wkly_wage": f"wage_{name}",
                              "oty_month3_emplvl_chg": f"jobs_{name}_yoy_chg",
                              "oty_month3_emplvl_pct_chg": f"jobs_{name}_yoy_pct",
                              "qtrly_estabs": f"estabs_{name}"})
        merged = d if merged is None else merged.join(d, how="outer")
    m = merged
    m["jobs_office_using"] = m[[f"jobs_{n}" for n in OFFICE]].sum(axis=1, min_count=1)
    chg = m[[f"jobs_{n}_yoy_chg" for n in OFFICE]].sum(axis=1, min_count=1)
    m["jobs_office_using_yoy_pct"] = (chg / (m["jobs_office_using"] - chg) * 100).where(
        (m["jobs_office_using"] - chg) > 0)
    m = m.reset_index()
    write_csv(m, OUT / "county_qcew.csv")
    meta = {"year": y, "quarter": q, "counties": int(len(m))}
    write_json(OUT / "qcew_meta.json", meta)
    return meta


def parse_laus(text: str) -> pd.DataFrame:
    rows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 9 or not parts[1].isdigit() or not parts[2].isdigit():
            continue
        period = parts[4].replace("(p)", "").strip()
        rows.append({
            "fips": parts[1].zfill(2) + parts[2].zfill(3),
            "period": pd.to_datetime(period, format="%b-%y", errors="coerce"),
            "preliminary": "(p)" in parts[4],
            "labor_force": pd.to_numeric(parts[5].replace(",", ""), errors="coerce"),
            "unemployed": pd.to_numeric(parts[7].replace(",", ""), errors="coerce"),
            "unemp_rate": pd.to_numeric(parts[8], errors="coerce"),
        })
    return pd.DataFrame(rows).dropna(subset=["period"])


def run_laus(http: Http) -> dict:
    # www.bls.gov wants a User-Agent that names a contact; data.bls.gov (QCEW) is fine with the generic one.
    from ..common import user_agent
    import zipfile
    r = http.get(LAUS, headers={"User-Agent": user_agent()})
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    name = sorted(zf.namelist(), key=lambda n: (not n.lower().endswith(".txt"), n))[0]
    raw = zf.read(name)
    if name.lower().endswith((".xlsx", ".xls")):
        x = pd.read_excel(io.BytesIO(raw), header=None, dtype=str).fillna("")
        text = "\n".join("|".join(str(v) for v in row) for row in x.itertuples(index=False))
    else:
        text = raw.decode("latin-1")
    df = parse_laus(text)
    last = df["period"].max()
    yago = last - pd.DateOffset(years=1)
    cur = df[df["period"] == last].set_index("fips")
    prv = df[df["period"] == yago].set_index("fips")
    out = pd.DataFrame({
        "unemp_rate": cur["unemp_rate"],
        "unemp_rate_yoy_chg": cur["unemp_rate"] - prv["unemp_rate"].reindex(cur.index),
        "labor_force": cur["labor_force"],
        "labor_force_yoy_pct": (cur["labor_force"] / prv["labor_force"].reindex(cur.index) - 1) * 100,
    }).reset_index()
    write_csv(out, OUT / "county_unemployment.csv")
    meta = {"month": last.strftime("%Y-%m"), "counties": int(len(out))}
    write_json(OUT / "laus_meta.json", meta)
    return meta


def run(http: Http | None = None, today: date | None = None) -> dict:
    http = http or Http(min_interval=0.5, headers=BLS_HEADERS)
    today = today or date.today()
    out = {}
    out["qcew"] = run_qcew(http, today)
    try:
        out["laus"] = run_laus(http)
    except Exception as e:
        log.warning("LAUS failed: %s", e)
        out["laus"] = {"error": str(e)}
    log.info("jobs: %s", out)
    return out

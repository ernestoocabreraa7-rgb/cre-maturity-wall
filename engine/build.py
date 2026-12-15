"""Join every source into one map-ready table per county.

Outputs (data/output/):
  county_metrics.csv    one row per county, every metric, flat columns
  county_metrics.json   same, keyed by FIPS, grouped by layer (what the map loads)
  top_loans.json        up to 15 most stressed CMBS properties per county (for the click panel)
  manifest.json         as-of date and coverage for each source
"""
from __future__ import annotations

import json
import math
import re

import numpy as np
import pandas as pd

from .common import DATA, log, read_json, write_csv, write_json
from .geo import load_counties
from . import insights, score
from .sources import cmbs

OUT = DATA / "output"
TYPES = ["Office", "Retail", "Multifamily", "Hotel", "Industrial", "Mixed use", "Self storage", "Healthcare",
         "Manufactured housing", "Other"]


def _slug(t: str) -> str:
    return t.lower().replace(" ", "_")


def cmbs_county(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df["active"] & df["fips"].notna() & (df["balance"] > 0)].copy()
    if d.empty:
        return pd.DataFrame(columns=["fips"])
    b = d["balance"]
    flags = {
        "maturing_12m": d["months_to_maturity"].between(-12, 12),
        "maturing_24m": d["months_to_maturity"].between(-12, 24),
        "dscr_below_1": d["dscr"] < 1.0,
        "delinquent_30p": d["delinquent_30p"],
        "special_servicing": d["special_servicing"],
        "watchlist_proxy": d["watchlist_proxy"],
        "distressed": d["distressed"],
        "foreclosure_reo": d["foreclosure_or_reo"],
    }
    for k, m in flags.items():
        d[f"bal_{k}"] = b.where(m.fillna(False), 0)
    for t in TYPES:
        d[f"bal_type_{_slug(t)}"] = b.where(d["property_type_name"] == t, 0)
    d["w_dscr"] = (d["dscr"].clip(upper=5) * b).where(d["dscr"].notna())
    d["w_dscr_b"] = b.where(d["dscr"].notna())
    d["w_occ"] = (d["occupancy"] * b).where(d["occupancy"].notna())
    d["w_occ_b"] = b.where(d["occupancy"].notna())
    g = d.groupby("fips")
    sums = g[[c for c in d.columns if c.startswith(("bal_", "w_"))]].sum()
    out = pd.DataFrame(index=sums.index)
    out["cmbs_properties"] = g["property_key"].nunique()
    out["cmbs_loans"] = g.apply(lambda x: x[["cik", "asset_number"]].drop_duplicates().shape[0], include_groups=False)
    out["cmbs_balance"] = g["balance"].sum()
    for k in flags:
        out[f"cmbs_bal_{k}"] = sums[f"bal_{k}"]
        out[f"cmbs_share_{k}"] = sums[f"bal_{k}"] / out["cmbs_balance"]
    for t in TYPES:
        out[f"cmbs_bal_{_slug(t)}"] = sums[f"bal_type_{_slug(t)}"]
    if "risk_severity" in d:
        # Properties by worst flag: 3 = in trouble now, 2 = warning sign only (see risk_flags).
        p = d.groupby(["fips", "property_key"]).agg(sev=("risk_severity", "max"), bal=("balance", "sum")).reset_index()
        for name, lvl in (("trouble", p["sev"] >= 3), ("warning", p["sev"] == 2)):
            q = p[lvl].groupby("fips")
            out[f"cmbs_props_{name}"] = q.size().reindex(out.index).fillna(0)
            out[f"cmbs_bal_{name}"] = q["bal"].sum().reindex(out.index).fillna(0)
    out["cmbs_wavg_dscr"] = sums["w_dscr"] / sums["w_dscr_b"].replace(0, np.nan)
    out["cmbs_wavg_occupancy"] = sums["w_occ"] / sums["w_occ_b"].replace(0, np.nan)
    off = d[d["property_type_name"] == "Office"]
    if len(off):
        og = off.groupby("fips")
        out["cmbs_office_share_distressed"] = og.apply(
            lambda x: x.loc[x["distressed"], "balance"].sum() / x["balance"].sum(), include_groups=False)
    return out.reset_index()


# Plain-English risk flags for one property. Severity 3 = in trouble now, 2 = warning sign,
# 1 = worth knowing but not a warning on its own (never puts a loan on the "warning signs" list).
def risk_flags(row) -> list[tuple[int, str]]:
    def num(k):
        v = row.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return None if math.isnan(v) else v

    f = []
    workout = row.get("workout_desc") if isinstance(row.get("workout_desc"), str) else ""
    if row.get("foreclosure_or_reo"):
        f.append((3, "Lender owns the property (REO)" if "REO" in workout else "In foreclosure"))
    status = row.get("payment_status_desc") if isinstance(row.get("payment_status_desc"), str) else ""
    if row.get("matured_unpaid"):
        f.append((3, "Past maturity, not paid off"))
    elif row.get("delinquent_30p"):
        f.append((3, status or "30+ days late"))
    if row.get("special_servicing") and not row.get("foreclosure_or_reo"):
        f.append((3, "With the special servicer" + (f" ({workout.lower()})" if workout and workout not in ("Other", "To be determined") else "")))
    dscr = num("dscr")
    if bool(row.get("noi_negative")) and str(row.get("noi_negative")).lower() == "true":
        f.append((2, "Property income does not cover its operating costs (negative NOI)"))
    if dscr is not None and row.get("dscr_source") != "loan-wide":
        if dscr < 1.0:
            f.append((2, f"Income does not cover the debt payment (DSCR {dscr:.2f})"))
        elif dscr < 1.10:
            f.append((2, f"Thin debt coverage (DSCR {dscr:.2f})"))
    occ, occ0 = num("occupancy"), num("occ_at_issue")
    hotel = row.get("property_type_name") == "Hotel"
    if occ == 0:
        occ = None  # 0% is usually a blank field in the filing, not an empty building
    if occ is not None:
        if occ < (0.55 if hotel else 0.80):
            f.append((2, f"Occupancy {occ * 100:.0f}%"))
        if occ0 is not None and occ0 - occ >= 0.20:
            f.append((2, f"Occupancy down {100 * (occ0 - occ):.0f} points since the loan was made"))
    lease = pd.to_datetime(row.get("tenant1_lease_exp"), errors="coerce")
    end = pd.to_datetime(row.get("period_end"), errors="coerce")
    if pd.notna(lease) and pd.notna(end) and end <= lease <= end + pd.Timedelta(days=365):
        f.append((2, "Biggest tenant's lease ends within 12 months"))
    # Advances on a loan that is current or under 30 days late are usually just payment timing, so only flag them otherwise.
    if (num("advances") or 0) > 0 and status not in ("", "Current", "In grace period", "Late, under 30 days"):
        f.append((2, "Servicer is covering missed payments"))
    m = num("months_to_maturity")
    if m is not None and 0 <= m <= 12 and not row.get("matured_unpaid"):
        f.append((1, "Due within 12 months"))
    if str(row.get("modified")).lower() == "true":
        f.append((1, "Loan has been modified"))
    return f


def fill_dscr(df: pd.DataFrame) -> pd.DataFrame:
    """Say where each DSCR comes from, and fill gaps where the filing allows.

    dscr_source: "latest" (most recent servicer figure), "at origination" (only the underwriting
    figure is filed), "loan-wide" (a property in a multi-property loan with no figure of its own:
    the loan's figure, reported on its first property), "negative income" (the property's latest
    NOI is below zero, so servicers leave DSCR blank or report it as 0 or negative; the engine
    drops those as invalid), or "not reported".
    """
    d = df.copy()
    recent = d["dscr_is_recent"].astype(str).str.lower().eq("true") if "dscr_is_recent" in d else False
    d["dscr_source"] = np.where(d["dscr"].notna(), np.where(recent, "latest", "at origination"), "not reported")
    noi = pd.to_numeric(d.get("noi_recent"), errors="coerce")
    neg = d["dscr"].isna() & (noi < 0)
    d.loc[neg, "dscr_source"] = "negative income"
    if {"cik", "asset_number", "property_seq"} <= set(d.columns):
        first = (d[d["dscr"].notna()].sort_values("property_seq")
                 .drop_duplicates(["cik", "asset_number"]).set_index(["cik", "asset_number"])["dscr"])
        key = pd.MultiIndex.from_frame(d[["cik", "asset_number"]])
        loan_dscr = pd.Series(first.reindex(key).to_numpy(), index=d.index)
        nprops = d.groupby(["cik", "asset_number"])["property_seq"].transform("count")
        fill = d["dscr"].isna() & ~neg & loan_dscr.notna() & (nprops > 1)
        d.loc[fill, "dscr"] = loan_dscr[fill]
        d.loc[fill, "dscr_source"] = "loan-wide"
    d["noi_negative"] = neg
    return d


def _tidy(v):
    """Filers sometimes send characters SEC stores as '??' (e.g. 'Caf??')."""
    if isinstance(v, str):
        v = v.replace("Caf??", "Café").replace("??", "")
        v = re.sub(r"(\(\d+\))+$", "", v).strip()  # footnote markers like "Aventura Mall(2)(33)"
    return v


def top_loans(df: pd.DataFrame, per_county: int = 15, coming_due: int = 8) -> dict:
    """Per county: properties with warning signs (worst first), then the biggest loans due within
    24 months that show no warning sign. Each property carries its plain-English flags."""
    d = df[df["active"] & df["fips"].notna() & (df["balance"] > 0)].copy()
    if d.empty:
        return {}
    if "dscr_source" not in d:
        d = fill_dscr(d)
    flags = d["risk_flags"] if "risk_flags" in d else d.apply(risk_flags, axis=1)
    d["flags"] = flags.map(lambda fl: [[sv, t] for sv, t in sorted(fl, key=lambda x: -x[0])])
    d["severity"] = flags.map(lambda fl: max([s for s, _ in fl], default=0))
    d["stress"] = flags.map(lambda fl: sum(s * s for s, _ in fl if s >= 2))
    # Collapse split notes on the same building across trusts.
    agg = d.groupby(["fips", "property_key"]).agg(
        property_name=("property_name", "first"), city=("city", "first"), state=("state", "first"),
        property_type=("property_type_name", "first"), balance=("balance", "sum"), dscr=("dscr", "first"), dscr_source=("dscr_source", "first"),
        occupancy=("occupancy", "first"), maturity=("maturity_effective", "max"),
        months_to_maturity=("months_to_maturity", "max"), payment_status=("payment_status_desc", "first"),
        special_servicing=("special_servicing", "max"), workout=("workout_desc", "first"),
        financials_end=("financials_end", "first"), severity=("severity", "max"), stress=("stress", "max"),
        flags=("flags", lambda x: max(x, key=len)), deals=("deal", lambda x: sorted(set(x))[:5]),
        tenant=("tenant1", "first"),
    ).reset_index()
    agg["list"] = np.where(agg["severity"] >= 2, "warning",
                           np.where(agg["months_to_maturity"].between(-12, 24), "due", ""))
    agg = agg.sort_values(["fips", "severity", "stress", "balance"], ascending=[True, False, False, False])
    out = {}
    for f, g in agg.groupby("fips"):
        warn = g[g["list"] == "warning"].head(per_county)
        due = g[g["list"] == "due"].sort_values("balance", ascending=False).head(coming_due)
        recs = pd.concat([warn, due]).drop(columns=["fips", "property_key", "stress"]).to_dict("records")
        if recs:
            out[f] = [{k: _tidy(_clean(v)) for k, v in r.items()} for r in recs]
    return out


def _clean(v):
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 4)
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if np.isnan(v) else round(float(v), 4)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, pd.Timestamp):
        return v.strftime("%Y-%m-%d")
    if v is pd.NaT:
        return None
    return v


SOURCES = [
    ("fdic", DATA / "fdic" / "county_bank_pressure.csv"),
    ("permits", DATA / "permits" / "county_permits.csv"),
    ("qcew", DATA / "jobs" / "county_qcew.csv"),
    ("laus", DATA / "jobs" / "county_unemployment.csv"),
    ("population", DATA / "extras" / "county_population.csv"),
    ("sba504", DATA / "extras" / "county_sba504.csv"),
    ("nri", DATA / "extras" / "county_nri.csv"),
    ("agency", DATA / "agency" / "fannie_county.csv"),
]
LAYERS = {
    "cmbs": "cmbs_", "banks": "bank_", "permits": "permits_", "jobs": ("jobs_", "wage_", "estabs_"),
    "unemployment": ("unemp_", "labor_force"), "population": ("population", "pop_", "domestic_"),
    "sba504": "sba504_", "risk": "nri_", "supply_demand": ("mf_units_per_new_job", "mf_permits_per_new_job"),
    "agency": "fnma_", "score": "score",
}


def run() -> dict:
    counties = load_counties()
    base = counties[["fips", "state", "name", "lat", "lon"]].copy()
    coverage = {}

    df_cmbs = cmbs.load_latest()
    if len(df_cmbs):
        df_cmbs["balance"] = pd.to_numeric(df_cmbs["balance"], errors="coerce")
        for c in ("dscr", "occupancy", "months_to_maturity"):
            df_cmbs[c] = pd.to_numeric(df_cmbs[c], errors="coerce")
        df_cmbs = fill_dscr(df_cmbs)
        df_cmbs["risk_flags"] = df_cmbs.apply(risk_flags, axis=1)
        df_cmbs["risk_severity"] = df_cmbs["risk_flags"].map(lambda fl: max([sv for sv, _ in fl], default=0))
        c = cmbs_county(df_cmbs)
        base = base.merge(c, on="fips", how="left")
        active = df_cmbs[df_cmbs["active"]]
        coverage["cmbs"] = {
            "trusts": int(df_cmbs["cik"].nunique()),
            "property_rows": int(len(df_cmbs)),
            "active_balance": float(active["balance"].sum()),
            "county_match_rate_by_balance": float(active.loc[active["fips"].notna(), "balance"].sum()
                                                  / max(active["balance"].sum(), 1)),
            "match_methods": active["fips_method"].value_counts(dropna=False).to_dict()
            if "fips_method" in active else {},
            "latest_filing": str(df_cmbs["filed"].max()),
        }
        write_json(OUT / "top_loans.json", top_loans(df_cmbs), indent=None)
        unmatched = active[active["fips"].isna()][["deal", "property_name", "city", "state", "zip", "county_name",
                                                    "balance"]]
        write_csv(unmatched.sort_values("balance", ascending=False), OUT / "cmbs_unmatched.csv")

    for name, path in SOURCES:
        if not path.exists():
            coverage[name] = {"status": "missing"}
            continue
        d = pd.read_csv(path, dtype={"fips": str})
        d["fips"] = d["fips"].str.zfill(5)
        d = d.drop_duplicates("fips")
        known = d["fips"].isin(base["fips"])
        coverage[name] = {"rows": int(len(d)), "matched_counties": int(known.sum())}
        base = base.merge(d[known], on="fips", how="left")

    # Simple cross-layer ratios for scoring in the next step.
    if {"permits_12m_units_mf", "population"} <= set(base.columns):
        base["permits_mf_per_1k_pop"] = base["permits_12m_units_mf"] / base["population"] * 1000
    if {"permits_12m_units_mf", "jobs_total_yoy_chg"} <= set(base.columns):
        base["mf_units_per_new_job"] = (base["permits_12m_units_mf"] / base["jobs_total_yoy_chg"]).where(
            base["jobs_total_yoy_chg"] > 0)

    base = score.score(base, df_cmbs if len(df_cmbs) else None)
    drivers = dict(zip(base["fips"], base.pop("score_drivers")))
    insights.run(base, df_cmbs, drivers)

    write_csv(base, OUT / "county_metrics.csv")
    nested = {}
    for rec in base.to_dict("records"):
        f = rec["fips"]
        entry = {"name": rec["name"], "state": rec["state"], "lat": _clean(rec["lat"]), "lon": _clean(rec["lon"])}
        for layer, prefix in LAYERS.items():
            vals = {k: _clean(v) for k, v in rec.items() if k.startswith(prefix) and _clean(v) is not None}
            if vals:
                entry[layer] = vals
        if drivers.get(f):
            entry.setdefault("score", {})["score_drivers"] = drivers[f]
        nested[f] = entry
    write_json(OUT / "county_metrics.json", nested, indent=None)

    runs = read_json(DATA / "state" / "runs.json", {})
    metas = {}
    for p in DATA.glob("*/*meta.json"):
        metas[f"{p.parent.name}/{p.stem}"] = json.loads(p.read_text())
    manifest = {"built_at": pd.Timestamp.utcnow().isoformat(), "counties": int(len(base)), "coverage": coverage,
                "source_meta": metas, "runs": runs}
    write_json(OUT / "manifest.json", manifest)
    log.info("built county_metrics: %d counties, %d columns", len(base), base.shape[1])
    return manifest

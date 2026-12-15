"""County CRE stress score (step 3).

One number per county, 0 to 100, read as "more stressed than N% of US counties". It blends three
pillars, each itself a 0-100 percentile score:

  loans    CMBS loan risk: share of loan balance that is distressed (special servicing, 30+ days late,
           foreclosure/REO, matured unpaid), maturing within 24 months, maturing within 24 months
           *and* hard to refinance (DSCR under 1.25, occupancy under 80% or already distressed),
           DSCR under 1.0, and on the watchlist proxy. Optional agency multifamily county aggregates
           (columns starting "fnma_") join this pillar when present.
  banks    Local bank CRE stress: CRE concentration vs capital, share of deposits at banks over the
           300% regulator flag or 100% construction flag, CRE noncurrent and past-due rates.
  market   Supply vs demand: job growth, office-using job growth, change in unemployment, apartment
           permits per 1,000 residents, permits per new job, population growth and domestic migration.

Each measure is pulled toward the national value when it rests on little data (credibility
weighting by loan count, population or deposits) and then ranked against well-measured counties,
so a county with one bad loan does not outrank Manhattan. A county with no tracked loans gets a
neutral loans pillar. Weights: loans 50%, banks 25%,
market 25%. The final score is the percentile rank of the weighted blend across all counties.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

PILLAR_WEIGHTS = {"loans": 0.50, "banks": 0.25, "market": 0.25}

# (column, weight, direction) where direction +1 means higher = more stress.
LOAN_METRICS = [
    ("cmbs_share_distressed", 0.30, 1),
    ("cmbs_share_maturing_24m", 0.15, 1),
    ("cmbs_share_hard_refi_24m", 0.20, 1),
    ("cmbs_share_dscr_below_1", 0.15, 1),
    ("cmbs_share_watchlist_proxy", 0.10, 1),
    ("cmbs_occ_drop_since_issue", 0.10, 1),
]
AGENCY_METRICS = [  # used only if present; blended into the loans pillar weighted by balance
    ("fnma_share_seriously_delinquent", 0.35, 1),
    ("fnma_share_dscr_below_1", 0.40, 1),
    ("fnma_share_maturing_24m", 0.25, 1),
]
BANK_METRICS = [
    ("bank_local_wavg_cre_conc_pct", 0.30, 1),
    ("bank_local_dep_share_cre_300", 0.20, 1),
    ("bank_local_dep_share_constr_100", 0.10, 1),
    ("bank_all_cre_noncurrent_rate", 0.28, 1),
    ("bank_all_cre_pastdue_rate", 0.12, 1),
]
MARKET_METRICS = [
    ("jobs_total_yoy_pct", 0.20, -1),
    ("jobs_office_using_yoy_pct", 0.15, -1),
    ("unemp_rate_yoy_chg", 0.15, 1),
    ("permits_mf_per_1k_pop", 0.15, 1),
    ("mf_permits_per_new_job", 0.10, 1),
    ("pop_growth_1y_pct", 0.10, -1),
    ("domestic_migration_rate", 0.15, -1),
]

LOAN_K = 8          # loans: a county with 8 loans is weighted half its own value, half the national value
POP_K = 25_000      # market metrics: population credibility constant
BANK_K = 200_000    # bank metrics: deposits ($ thousands) credibility constant

LABELS = {
    "cmbs_share_distressed": "of CMBS loan balance is in special servicing, late, or in foreclosure",
    "cmbs_share_maturing_24m": "of CMBS loan balance comes due within 24 months",
    "cmbs_share_hard_refi_24m": "of CMBS balance comes due within 24 months with weak DSCR or occupancy",
    "cmbs_share_dscr_below_1": "of CMBS balance has a DSCR under 1.0 (income does not cover the debt payment)",
    "cmbs_share_watchlist_proxy": "of CMBS balance trips a watchlist trigger",
    "cmbs_occ_drop_since_issue": "points of occupancy lost since the CMBS loans were made",
    "fnma_share_seriously_delinquent": "of Fannie Mae apartment loan balance is seriously delinquent",
    "fnma_share_dscr_below_1": "of Fannie Mae apartment loan balance has a DSCR under 1.0",
    "fnma_share_maturing_24m": "of Fannie Mae apartment loan balance matures within 24 months",
    "bank_local_wavg_cre_conc_pct": "average CRE loans to capital at local banks (regulators flag 300%)",
    "bank_local_dep_share_cre_300": "of local deposits sit at banks over the 300% CRE concentration flag",
    "bank_local_dep_share_constr_100": "of local deposits sit at banks over the 100% construction loan flag",
    "bank_all_cre_noncurrent_rate": "of bank CRE loans here are noncurrent",
    "bank_all_cre_pastdue_rate": "of bank CRE loans here are 30-89 days past due",
    "jobs_total_yoy_pct": "job growth over the last year",
    "jobs_office_using_yoy_pct": "office-using job growth over the last year",
    "unemp_rate_yoy_chg": "point change in unemployment rate vs a year ago",
    "permits_mf_per_1k_pop": "apartment units permitted per 1,000 residents in 12 months",
    "mf_permits_per_new_job": "apartment units permitted per net new job",
    "pop_growth_1y_pct": "population growth last year",
    "domestic_migration_rate": "net domestic migration per 1,000 residents",
}
PCT_COLS = {c for c in LABELS if "share" in c or c.endswith("_rate") and c.startswith("bank")}


def cmbs_extra(df: pd.DataFrame) -> pd.DataFrame:
    """County CMBS measures the build step does not already make (hard-to-refi share, occupancy drift)."""
    d = df[df["active"] & df["fips"].notna() & (df["balance"] > 0)].copy()
    if d.empty:
        return pd.DataFrame(columns=["fips"])
    b = d["balance"]
    m24 = d["months_to_maturity"].between(-12, 24)
    weak = (d["dscr"] < 1.25) | (d["occupancy"] < 0.80) | d["distressed"]
    occ_issue = pd.to_numeric(d.get("occ_at_issue"), errors="coerce")
    both = d["occupancy"].notna() & occ_issue.notna()
    d["_hard"] = b.where(m24 & weak.fillna(False), 0)
    d["_occ_drop"] = ((occ_issue - d["occupancy"]) * b).where(both, 0)
    d["_occ_b"] = b.where(both, 0)
    g = d.groupby("fips")
    out = pd.DataFrame({
        "cmbs_share_hard_refi_24m": g["_hard"].sum() / g["balance"].sum(),
        "cmbs_occ_drop_since_issue": 100 * g["_occ_drop"].sum() / g["_occ_b"].sum().replace(0, np.nan),
    })
    return out.reset_index()


def _shrink(v: pd.Series, n: pd.Series, k: float, w: pd.Series) -> pd.Series:
    """Credibility-weight county values toward the exposure-weighted national value."""
    ok = v.notna() & (w.fillna(0) > 0)
    if not ok.any():
        return v
    center = float(np.average(v[ok], weights=w[ok]))
    n = n.fillna(0).clip(lower=0)
    return (v * n + center * k) / (n + k)


def _ecdf(ref: np.ndarray, x: pd.Series) -> pd.Series:
    """Percentile (0-100) of each x within the reference values, ties counted half."""
    ref = np.sort(ref[~np.isnan(ref)])
    lo = np.searchsorted(ref, x.to_numpy(), side="left")
    hi = np.searchsorted(ref, x.to_numpy(), side="right")
    return pd.Series(100 * (lo + hi) / 2 / max(len(ref), 1), index=x.index).where(x.notna())


def _pillar(base: pd.DataFrame, metrics, n: pd.Series, k: float, w: pd.Series, ref_n: float):
    """Weighted average of metric percentiles (0-100, higher = more stress).

    Each metric is shrunk toward the national value by credibility n/(n+k), then placed within the
    distribution of well-measured counties (n >= ref_n). This keeps small samples, which are often
    exactly zero or exactly 100%, from crowding the ranks.
    """
    n = n.fillna(0)
    pcts, wts = {}, {}
    for col, weight, direction in metrics:
        if col not in base:
            continue
        v = _shrink(base[col].where(n > 0), n, k, w.fillna(0)) * direction
        ref = v[(n >= ref_n) & v.notna()]
        if len(ref) < 10:
            continue
        pcts[col] = _ecdf(ref.to_numpy(dtype=float), v)
        wts[col] = weight
    if not pcts:
        return pd.Series(np.nan, index=base.index), {}
    p = pd.DataFrame(pcts)
    wmat = p.notna() * pd.Series(wts)
    score = (p.fillna(0) * wmat).sum(axis=1) / wmat.sum(axis=1).replace(0, np.nan)
    score = score.where(wmat.sum(axis=1) >= 0.5 * sum(wts.values()))
    return score, pcts


def score(base: pd.DataFrame, df_cmbs: pd.DataFrame | None = None) -> pd.DataFrame:
    """Return base with score columns added."""
    b = base.copy()
    if df_cmbs is not None and len(df_cmbs):
        b = b.drop(columns=[c for c in ("cmbs_share_hard_refi_24m", "cmbs_occ_drop_since_issue") if c in b])
        b = b.merge(cmbs_extra(df_cmbs), on="fips", how="left")
    # Apartment permits per net new job; job losses with new supply rank worst.
    if {"permits_12m_units_mf", "jobs_total_yoy_chg"} <= set(b.columns):
        mf, dj = b["permits_12m_units_mf"], b["jobs_total_yoy_chg"]
        b["mf_permits_per_new_job"] = np.where(mf.fillna(0) <= 0, 0.0,
                                               np.where(dj > 0, mf / dj.where(dj > 0), mf.fillna(0) + 1e6))
        b.loc[mf.isna() | dj.isna(), "mf_permits_per_new_job"] = np.nan

    nan = pd.Series(np.nan, index=b.index)
    cmbs_n = b.get("cmbs_loans", nan).fillna(0)
    loan_raw, loan_p = _pillar(b, LOAN_METRICS, cmbs_n, LOAN_K, b.get("cmbs_balance", nan), ref_n=20)
    loan_n = cmbs_n.copy()
    if any(c in b for c, _, _ in AGENCY_METRICS):
        ag_n = b.get("fnma_loans", nan).fillna(0)
        ag_raw, ag_p = _pillar(b, AGENCY_METRICS, ag_n, LOAN_K, b.get("fnma_upb", nan), ref_n=20)
        cb = b.get("cmbs_balance", nan).fillna(0).where(loan_raw.notna(), 0)
        ab = b.get("fnma_upb", nan).fillna(0).where(ag_raw.notna(), 0)
        tot = (cb + ab).replace(0, np.nan)
        loan_raw = ((loan_raw.fillna(0) * cb + ag_raw.fillna(0) * ab) / tot)
        loan_p.update(ag_p)
        loan_n = cmbs_n + ag_n
    has_loans = loan_raw.notna()
    pop = b.get("population", nan)
    deposits = b.get("bank_all_deposits_k", nan)
    bank_raw, bank_p = _pillar(b, BANK_METRICS, deposits.where(deposits.notna(), 0), BANK_K, deposits, ref_n=BANK_K)
    market_raw, market_p = _pillar(b, MARKET_METRICS, pop.where(pop.notna(), 0), POP_K, pop, ref_n=POP_K)

    # A county with no tracked loans gets a neutral loans pillar.
    pill = pd.DataFrame({"loans": loan_raw.fillna(50), "banks": bank_raw.fillna(50), "market": market_raw.fillna(50)})
    composite = (pill * pd.Series(PILLAR_WEIGHTS)).sum(axis=1)
    composite = composite.where(bank_raw.notna() | market_raw.notna() | has_loans)

    b["score"] = (composite.rank(pct=True) * 100).round(1)
    b["score_raw"] = composite.round(2)
    b["score_loans"] = loan_raw.round(1)
    b["score_banks"] = bank_raw.round(1)
    b["score_market"] = market_raw.round(1)
    b["score_band"] = pd.cut(b["score"], [-1, 40, 70, 90, 101], labels=["Low", "Elevated", "High", "Severe"]).astype(str)
    b.loc[b["score"].isna(), "score_band"] = None
    b["score_has_loans"] = has_loans
    b["score_confidence"] = np.select([loan_n >= 20, loan_n >= 5], ["High", "Medium"], "Low")
    b["score_rank"] = b["score_raw"].rank(ascending=False, method="min")

    allp = {**loan_p, **bank_p, **market_p}
    weights = {c: wt * PILLAR_WEIGHTS[p] for p, ms in (("loans", LOAN_METRICS + AGENCY_METRICS),
                                                       ("banks", BANK_METRICS), ("market", MARKET_METRICS))
               for c, wt, _ in ms}
    b["score_drivers"] = _drivers(b, allp, weights)
    return b


def _fmt(col: str, v: float) -> str:
    if col in PCT_COLS:
        return f"{v * 100:.1f}%" if v < 0.095 else f"{v * 100:.0f}%"
    if col.endswith("_pct") and col.startswith("bank"):
        return f"{v:.0f}%"
    if col.endswith("_yoy_pct") or col == "pop_growth_1y_pct":
        return f"{v:+.1f}%"
    if col == "unemp_rate_yoy_chg":
        return f"{v:+.1f}"
    if col == "mf_permits_per_new_job":
        return "new supply while jobs fell:" if v >= 1e6 else f"{v:.1f}"
    return f"{v:.1f}"


def _drivers(b: pd.DataFrame, pcts: dict, weights: dict, top: int = 3) -> list:
    """Top reasons a county scores high: metrics ranked by (percentile - 50) x weight, only above the 70th pctile."""
    if not pcts:
        return [[] for _ in range(len(b))]
    p = pd.DataFrame(pcts)
    contrib = (p - 50).mul(pd.Series(weights)[p.columns], axis=1)
    out = []
    for i in range(len(b)):
        row = contrib.iloc[i].dropna().sort_values(ascending=False)
        items = []
        for col in row.index:
            if len(items) >= top or p.iloc[i][col] < 70:
                break
            v = b.iloc[i].get(col)
            if v is None or pd.isna(v):
                continue
            items.append({"metric": col, "value": None if v >= 1e6 else round(float(v), 4),
                          "pctile": round(float(p.iloc[i][col]), 1), "text": f"{_fmt(col, v)} {LABELS[col]}"})
        out.append(items)
    return out

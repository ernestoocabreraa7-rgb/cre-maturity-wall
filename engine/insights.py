"""Extra outputs for the website: county CMBS detail, the "new this week" feed and score history.

  data/output/cmbs_county_detail.json  per county: maturity wall by year, balance by property type
                                       (total, distressed, maturing in 24 months), occupancy/DSCR now vs at issue
  data/output/events.json              loan events, newest first (special servicing transfers, new
                                       delinquencies, foreclosures, maturity defaults, cures, new deals)
  data/history/score_weekly.csv        one column per ISO week: county stress score
  data/history/cmbs_weekly.csv         one column per ISO week: CMBS distressed share of balance
  data/output/summary.json             national headline numbers

Events come from comparing each property's status with the last build's snapshot
(data/state/cmbs_snapshot.csv.gz), so they start accruing from the first run. The very first run
seeds the feed with special servicing transfers dated in the filings.
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from .common import DATA, STATE, log, read_json, write_csv, write_json

OUT = DATA / "output"
HIST = DATA / "history"
SNAP = STATE / "cmbs_snapshot.csv.gz"
EVENTS = OUT / "events.json"
EVENT_DAYS = 120
TYPE_CODES = {"Office": "OF", "Retail": "RT", "Multifamily": "MF", "Hotel": "LO", "Industrial": "IN",
              "Mixed use": "MU", "Self storage": "SS", "Healthcare": "HC", "Manufactured housing": "MH", "Other": "OT"}
FLAGS = ["special_servicing", "delinquent_30p", "foreclosure_or_reo", "matured_unpaid"]
EVENT_TEXT = {
    ("special_servicing", True): "Sent to special servicing",
    ("special_servicing", False): "Returned from special servicing",
    ("delinquent_30p", True): "Became 30+ days late",
    ("delinquent_30p", False): "Caught up on payments",
    ("foreclosure_or_reo", True): "Foreclosure or lender took the property",
    ("matured_unpaid", True): "Hit maturity without paying off",
}
NEGATIVE = {"Sent to special servicing", "Became 30+ days late", "Foreclosure or lender took the property",
            "Hit maturity without paying off"}


def _active(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or not len(df):
        return pd.DataFrame()
    return df[df["active"] & df["fips"].notna() & (pd.to_numeric(df["balance"], errors="coerce") > 0)].copy()


def _num(x):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return None if np.isnan(f) else round(f, 4)


# ---------------------------------------------------------------- county detail

def county_detail(d: pd.DataFrame, today: date) -> dict:
    if d.empty:
        return {}
    d = d.copy()
    mat = pd.to_datetime(d["maturity_effective"], errors="coerce")
    yr = mat.dt.year
    this = today.year
    d["bucket"] = np.where(yr.isna(), "Unknown",
                           np.where(yr <= this, f"{this} or past due",
                                    np.where(yr >= this + 6, f"{this + 6}+", yr.astype("Int64").astype(str))))
    d["m24"] = d["months_to_maturity"].between(-12, 24)
    if "risk_severity" in d:  # "in trouble now" as the site defines it (build.risk_flags severity 3)
        d["distressed"] = d["risk_severity"] >= 3
    d["tcode"] = d["property_type_name"].map(TYPE_CODES).fillna("OT")
    occ_i = pd.to_numeric(d.get("occ_at_issue"), errors="coerce")
    dscr_i = pd.to_numeric(d.get("dscr_ncf_issue"), errors="coerce")
    out = {}
    for f, g in d.groupby("fips"):
        b = g["balance"]
        wall = (g.groupby("bucket").apply(lambda x: [round(x["balance"].sum()), round(x.loc[x["distressed"], "balance"].sum())],
                                         include_groups=False).to_dict())
        types = {}
        for t, x in g.groupby("tcode"):
            types[t] = [round(x["balance"].sum()), round(x.loc[x["distressed"], "balance"].sum()),
                        round(x.loc[x["m24"], "balance"].sum()), int(x["property_key"].nunique())]
        both_o = g["occupancy"].notna() & occ_i[g.index].notna()
        both_d = g["dscr"].notna() & dscr_i[g.index].notna()
        rec = {"wall": wall, "types": types}
        if both_o.any():
            w = b[both_o]
            rec["occ_issue"] = _num(np.average(occ_i[g.index][both_o], weights=w))
            rec["occ_now"] = _num(np.average(g["occupancy"][both_o], weights=w))
        if both_d.any():
            w = b[both_d]
            rec["dscr_issue"] = _num(np.average(dscr_i[g.index][both_d].clip(upper=5), weights=w))
            rec["dscr_now"] = _num(np.average(g["dscr"][both_d].clip(upper=5), weights=w))
        out[f] = rec
    return out


# ---------------------------------------------------------------- events

def _snapshot(d: pd.DataFrame) -> pd.DataFrame:
    s = d[["cik", "asset_number", "property_seq", "accession", "filed", "fips", "property_key", "property_name",
           "city", "state", "property_type_name", "balance", "deal"] + FLAGS].copy()
    s["key"] = s["cik"].astype(str) + "|" + s["asset_number"].astype(str) + "|" + s["property_seq"].astype(str)
    return s


def _event(row, kind: str, when: str) -> dict:
    return {"date": str(when)[:10], "type": kind, "negative": kind in NEGATIVE, "fips": row["fips"],
            "property": row.get("property_name") if isinstance(row.get("property_name"), str) else None,
            "city": row.get("city") if isinstance(row.get("city"), str) else None, "state": row.get("state"),
            "property_type": row.get("property_type_name"), "balance": _num(row.get("balance")),
            "deal": row.get("deal"), "key": row.get("property_key")}


def events(d: pd.DataFrame, today: date) -> list:
    old_events = read_json(EVENTS, {}).get("events", [])
    new = []
    cur = _snapshot(d)
    if SNAP.exists():
        prev = pd.read_csv(SNAP, dtype={"fips": str, "cik": str, "key": str, "accession": str})
        for c in FLAGS:
            prev[c] = prev[c].astype(str).str.lower().eq("true")
        m = cur.merge(prev[["key", "accession"] + FLAGS], on="key", how="left", suffixes=("", "_prev"))
        changed = m[m["accession_prev"].notna() & (m["accession"] != m["accession_prev"])]
        for flag in FLAGS:
            for to in (True, False):
                kind = EVENT_TEXT.get((flag, to))
                if not kind:
                    continue
                hit = changed[(changed[flag] == to) & (changed[f"{flag}_prev"] == (not to))]
                new += [_event(r, kind, r["filed"]) for _, r in hit.iterrows()]
        # Trusts never seen before = new CMBS deals.
        known_ciks = set(prev["cik"].astype(str))
        fresh = cur[~cur["cik"].astype(str).isin(known_ciks)]
        for deal, g in fresh.groupby("deal"):
            new.append({"date": str(g["filed"].max())[:10], "type": "New CMBS deal filed", "negative": False,
                        "fips": None, "property": deal, "city": None, "state": None, "property_type": None,
                        "balance": _num(g["balance"].sum()), "deal": deal, "key": f"deal|{deal}",
                        "loans": int(g["asset_number"].nunique()), "counties": int(g["fips"].nunique())})
    elif not old_events:
        # First run: seed with special servicing transfers dated in the filings.
        since = (today - timedelta(days=EVENT_DAYS)).isoformat()
        x = d[d["special_servicing"] & d["ss_transfer_date"].notna()].copy()
        x["ss_transfer_date"] = pd.to_datetime(x["ss_transfer_date"], errors="coerce").dt.strftime("%Y-%m-%d")
        x = x[x["ss_transfer_date"] >= since]
        new += [_event(r, "Sent to special servicing", r["ss_transfer_date"]) for _, r in x.iterrows()]
    write_csv(cur.drop(columns=["deal"]), SNAP)

    # Collapse split notes of one property (held by several trusts) into one event with the summed balance.
    merged = {}
    for e in new:
        k = (e.get("key"), e["type"], e.get("fips"))
        if k in merged:
            merged[k]["balance"] = round((merged[k].get("balance") or 0) + (e.get("balance") or 0))
        else:
            merged[k] = dict(e)
    cutoff = (today - timedelta(days=EVENT_DAYS)).isoformat()
    out = {}
    for e in old_events + list(merged.values()):
        k = (e.get("key"), e["type"], e.get("fips"))
        if e["date"] >= cutoff and k not in out:
            out[k] = e
    out = sorted(out.values(), key=lambda e: (e["date"], e.get("balance") or 0), reverse=True)
    log.info("events: %d new, %d in feed", len(merged), len(out))
    return out


# ---------------------------------------------------------------- history

def _week_label(today: date) -> str:
    monday = today - timedelta(days=today.weekday())
    return monday.isoformat()


def history(base: pd.DataFrame, today: date) -> None:
    col = _week_label(today)
    series = {
        "score_weekly.csv": base.set_index("fips")["score"],
        "cmbs_weekly.csv": base.set_index("fips").get("cmbs_share_distressed"),
    }
    for name, s in series.items():
        if s is None:
            continue
        p = HIST / name
        h = pd.read_csv(p, dtype={"fips": str}).set_index("fips") if p.exists() else pd.DataFrame(index=s.index)
        h[col] = s.round(4)
        h = h.reindex(columns=sorted(h.columns))
        write_csv(h.reset_index().rename(columns={"index": "fips"}), p)


# ---------------------------------------------------------------- summary

def summary(base: pd.DataFrame, d: pd.DataFrame, ev: list, today: date) -> dict:
    s = {"as_of": today.isoformat(), "counties": int(len(base)),
         "counties_scored": int(base["score"].notna().sum()),
         "bands": base["score_band"].value_counts().to_dict()}
    if len(d):
        b = d["balance"]
        s["cmbs"] = {
            "balance": round(b.sum()), "properties": int(d["property_key"].nunique()),
            "deals": int(d["cik"].nunique()), "counties": int(d["fips"].nunique()),
            "distressed": round(b[d["distressed"]].sum()),
            "special_servicing": round(b[d["special_servicing"]].sum()),
            "delinquent_30p": round(b[d["delinquent_30p"]].sum()),
            "maturing_24m": round(b[d["months_to_maturity"].between(-12, 24)].sum()),
            "latest_filing": str(d["filed"].max())[:10],
        }
    if "fnma_upb" in base:
        s["agency"] = {"balance": round(base["fnma_upb"].sum()), "counties": int(base["fnma_upb"].notna().sum())}
    week_ago = (today - timedelta(days=7)).isoformat()
    s["events_7d"] = sum(1 for e in ev if e["date"] >= week_ago)
    return s


def run(base: pd.DataFrame, df_cmbs: pd.DataFrame | None, drivers: dict, today: date | None = None) -> None:
    today = today or date.today()
    d = _active(df_cmbs)
    if len(d):
        for c in ("balance", "dscr", "occupancy", "months_to_maturity"):
            d[c] = pd.to_numeric(d[c], errors="coerce")
        write_json(OUT / "cmbs_county_detail.json", county_detail(d, today), indent=None)
        ev = events(d, today)
        write_json(EVENTS, {"built": today.isoformat(), "events": ev}, indent=None)
    else:
        ev = read_json(EVENTS, {}).get("events", [])
    history(base, today)
    write_json(OUT / "summary.json", summary(base, d, ev, today))

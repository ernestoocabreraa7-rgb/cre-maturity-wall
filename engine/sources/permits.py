"""New housing supply from the Census Building Permits Survey (monthly county files).

File: https://www2.census.gov/econ/bps/County/coYYMMc.txt
Columns after the 6 ID columns come in groups of (buildings, units, value) for
1-unit, 2-unit, 3-4 unit and 5+ unit buildings; the first 12 are the estimates (with
imputation), the next 12 are reported-only. We use the estimates.
5+ unit buildings = multifamily (apartment) supply. Residential only.
"""
from __future__ import annotations

from datetime import date

import pandas as pd

from ..common import CACHE, DATA, Http, log, write_csv, write_json

URL = "https://www2.census.gov/econ/bps/County/co{yymm}c.txt"
OUT = DATA / "permits"
GROUPS = ["u1", "u2", "u34", "u5p"]


def parse_bps(text: str) -> pd.DataFrame:
    rows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 18 or not parts[0].isdigit() or len(parts[0]) != 6:
            continue
        rec = {"period": parts[0], "fips": parts[1].zfill(2) + parts[2].zfill(3), "name": parts[5]}
        for i, g in enumerate(GROUPS):
            b, u, v = parts[6 + 3 * i: 9 + 3 * i]
            rec[f"{g}_bldgs"] = pd.to_numeric(b, errors="coerce")
            rec[f"{g}_units"] = pd.to_numeric(u, errors="coerce")
            rec[f"{g}_value"] = pd.to_numeric(v, errors="coerce")
        rows.append(rec)
    return pd.DataFrame(rows)


def months_back(start: date, n: int):
    y, m = start.year, start.month
    for _ in range(n):
        yield y, m
        m -= 1
        if m == 0:
            y, m = y - 1, 12


def run(http: Http | None = None, today: date | None = None) -> dict:
    http = http or Http(min_interval=0.2)
    today = today or date.today()
    frames = []
    for y, m in months_back(today, 30):
        yymm = f"{y % 100:02d}{m:02d}"
        path = CACHE / "permits" / f"co{yymm}c.txt"
        # Recent months get revised; refresh the newest 3 files each run.
        fresh = len(frames) < 3
        p = http.cached(URL.format(yymm=yymm), path, max_age_hours=24 if fresh else None, ok404=True)
        if p is None:
            continue
        frames.append(parse_bps(p.read_text(encoding="latin-1")))
        if len(frames) >= 24:
            break
    if not frames:
        raise RuntimeError("no permit files found")
    df = pd.concat(frames, ignore_index=True)
    periods = sorted(df["period"].unique(), reverse=True)
    last12, prev12 = periods[:12], periods[12:24]
    df["units_total"] = df[[f"{g}_units" for g in GROUPS]].sum(axis=1)
    df["units_mf"] = df["u5p_units"]
    df["value_total"] = df[[f"{g}_value" for g in GROUPS]].sum(axis=1)
    cur = df[df["period"].isin(last12)].groupby("fips")[["units_total", "units_mf", "value_total"]].sum()
    prv = df[df["period"].isin(prev12)].groupby("fips")[["units_total", "units_mf"]].sum()
    out = cur.add_prefix("permits_12m_").join(prv.add_prefix("permits_prev12m_"), how="left").reset_index()
    out["permits_mf_yoy"] = (out["permits_12m_units_mf"] / out["permits_prev12m_units_mf"] - 1).where(
        out["permits_prev12m_units_mf"] > 0)
    out["permits_total_yoy"] = (out["permits_12m_units_total"] / out["permits_prev12m_units_total"] - 1).where(
        out["permits_prev12m_units_total"] > 0)
    latest = df[df["period"] == periods[0]][["fips", "units_total", "units_mf"]].rename(
        columns={"units_total": "permits_latest_month_units", "units_mf": "permits_latest_month_mf"})
    out = out.merge(latest, on="fips", how="left")
    write_csv(out, OUT / "county_permits.csv")
    meta = {"latest_month": periods[0], "window_12m": [last12[-1], last12[0]], "months_loaded": len(periods),
            "counties": int(len(out))}
    write_json(OUT / "meta.json", meta)
    log.info("permits: %s", meta)
    return meta

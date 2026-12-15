"""Assemble the static website (step 4) from data/output.

  python -m engine.site --out _site

Copies site/ (HTML, JS, CSS, map geometry) and writes compact data files the page loads:
  data/map.json          one small record per county: score, pillars, headline loan numbers, type mix
  data/detail/<ST>.json  everything for the click panel, one file per state (loaded on demand)
  data/events.json       "new this week" feed with county names
  data/summary.json      national headline numbers and source dates
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
from pathlib import Path

import pandas as pd

from .common import DATA, ROOT, read_json

OUT = DATA / "output"
SITE_SRC = ROOT / "site"


def _r(v, nd=4):
    if v is None:
        return None
    if isinstance(v, float):
        if math.isnan(v):
            return None
        return round(v, nd)
    return v


def _dump(obj, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, separators=(",", ":"), default=str))


def build(out: Path) -> dict:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(SITE_SRC, out)
    d = out / "data"
    metrics = read_json(OUT / "county_metrics.json", {})
    top = read_json(OUT / "top_loans.json", {})
    detail = read_json(OUT / "cmbs_county_detail.json", {})
    hist = {}
    for name, key in (("score_weekly.csv", "score"), ("cmbs_weekly.csv", "distressed")):
        p = DATA / "history" / name
        if p.exists():
            h = pd.read_csv(p, dtype={"fips": str}).set_index("fips")
            for f, row in h.iterrows():
                pts = [[c, _r(float(v))] for c, v in row.items() if pd.notna(v)]
                hist.setdefault(f, {})[key] = pts

    compact, by_state = {}, {}
    for f, m in metrics.items():
        sc = m.get("score", {})
        cm = m.get("cmbs", {})
        ag = m.get("agency", {})
        rec = {
            "n": m["name"], "s": m["state"], "sc": sc.get("score"), "b": sc.get("score_band"),
            "l": sc.get("score_loans"), "k": sc.get("score_banks"), "m": sc.get("score_market"),
            "c": sc.get("score_confidence"), "r": sc.get("score_rank"),
            "cb": _r(cm.get("cmbs_balance"), 0), "cm": _r(cm.get("cmbs_bal_maturing_24m"), 0),
            "cd": _r(cm.get("cmbs_bal_distressed"), 0), "fb": _r(ag.get("fnma_upb"), 0),
            "fd": ag.get("fnma_share_dscr_below_1"), "p": m.get("population", {}).get("population"),
        }
        if f in detail:
            rec["t"] = detail[f].get("types")
        compact[f] = {k: v for k, v in rec.items() if v is not None}
        by_state.setdefault(m["state"], {})[f] = {
            "m": m, "loans": top.get(f, []), "cmbs": detail.get(f), "hist": hist.get(f, {}),
        }
    _dump(compact, d / "map.json")
    for st, recs in by_state.items():
        _dump(recs, d / "detail" / f"{st}.json")

    ev = read_json(OUT / "events.json", {}).get("events", [])
    for e in ev:
        f = e.get("fips")
        if f and f in metrics:
            e["county"] = f"{metrics[f]['name']}, {metrics[f]['state']}"
    _dump({"events": ev[:400]}, d / "events.json")

    summary = read_json(OUT / "summary.json", {})
    manifest = read_json(OUT / "manifest.json", {})
    summary["sources"] = manifest.get("source_meta", {})
    summary["built_at"] = manifest.get("built_at")
    summary["agency_meta"] = read_json(DATA / "agency" / "meta.json", None)
    _dump(summary, d / "summary.json")
    for name in ("county_metrics.csv",):
        if (OUT / name).exists():
            shutil.copy(OUT / name, d / name)
    return {"counties": len(compact), "states": len(by_state), "events": len(ev)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default="_site")
    a = ap.parse_args(argv)
    print(build(Path(a.out)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

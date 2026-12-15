import json

import numpy as np
import pandas as pd

from engine import insights, score, site


def _base(n=60, seed=0):
    rng = np.random.default_rng(seed)
    b = pd.DataFrame({"fips": [f"{i:05d}" for i in range(1, n + 1)], "state": "TX",
                      "name": [f"C{i}" for i in range(n)], "lat": 30.0, "lon": -97.0})
    b["cmbs_loans"] = rng.integers(20, 200, n).astype(float)
    b["cmbs_balance"] = b["cmbs_loans"] * 1e7
    for c, _, _ in score.LOAN_METRICS:
        b[c] = rng.uniform(0, 0.3, n)
    for c, _, _ in score.BANK_METRICS:
        b[c] = rng.uniform(0, 1, n)
    for c, _, _ in score.MARKET_METRICS:
        b[c] = rng.normal(0, 2, n)
    b["bank_all_deposits_k"] = 5e6
    b["population"] = 500_000.0
    return b


def test_score_range_and_order():
    b = _base()
    b.loc[0, [c for c, _, _ in score.LOAN_METRICS]] = 0.9   # clearly the worst loans
    b.loc[1, [c for c, _, _ in score.LOAN_METRICS]] = 0.0   # clearly the best loans
    out = score.score(b)
    assert out["score"].between(0, 100).all()
    assert out.loc[0, "score_loans"] > 95 and out.loc[1, "score_loans"] < 10
    assert out.loc[0, "score"] > out.loc[1, "score"]
    assert set(out["score_band"]) <= {"Low", "Elevated", "High", "Severe"}
    assert out.loc[0, "score_drivers"] and out.loc[0, "score_drivers"][0]["text"]


def test_small_sample_does_not_top_ranking():
    b = _base()
    b.loc[2, [c for c, _, _ in score.LOAN_METRICS]] = 1.0
    b.loc[2, "cmbs_loans"] = 1
    b.loc[3, [c for c, _, _ in score.LOAN_METRICS]] = 0.6
    b.loc[3, "cmbs_loans"] = 300
    out = score.score(b)
    assert out.loc[3, "score_loans"] > out.loc[2, "score_loans"]


def test_no_loans_gets_neutral_loan_pillar():
    b = _base()
    b.loc[4, "cmbs_loans"] = np.nan
    b.loc[4, [c for c, _, _ in score.LOAN_METRICS]] = np.nan
    out = score.score(b)
    assert pd.isna(out.loc[4, "score_loans"]) and not out.loc[4, "score_has_loans"]
    assert pd.notna(out.loc[4, "score"])


def _loans():
    return pd.DataFrame({
        "cik": ["1", "1", "2"], "asset_number": [1, 2, 1], "property_seq": [0, 0, 0], "accession": ["a", "a", "b"],
        "filed": ["2026-12-01"] * 3, "fips": ["00001", "00001", "00002"], "property_key": ["p1", "p2", "p3"],
        "property_name": ["One", "Two", "Three"], "city": ["X"] * 3, "state": ["TX"] * 3,
        "property_type_name": ["Office", "Multifamily", "Retail"], "balance": [1e7, 2e7, 3e7], "deal": ["D1", "D1", "D2"],
        "special_servicing": [False, False, True], "delinquent_30p": [False] * 3, "foreclosure_or_reo": [False] * 3,
        "matured_unpaid": [False] * 3, "distressed": [False, False, True], "active": [True] * 3,
        "maturity_effective": ["2027-01-01", "2030-01-01", "2026-06-01"], "months_to_maturity": [12.0, 48.0, -6.0],
        "dscr": [1.1, 1.5, 0.8], "occupancy": [0.8, 0.95, 0.6], "occ_at_issue": [0.95, 0.95, 0.9],
        "dscr_ncf_issue": [1.6, 1.5, 1.4], "ss_transfer_date": [None, None, "2026-11-20"],
    })


def test_events_from_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(insights, "SNAP", tmp_path / "snap.csv.gz")
    monkeypatch.setattr(insights, "EVENTS", tmp_path / "events.json")
    today = pd.Timestamp("2026-12-15").date()
    d = _loans()
    first = insights.events(d, today)
    assert [e["type"] for e in first] == ["Sent to special servicing"]  # seeded from the transfer date
    d2 = d.copy()
    d2.loc[0, ["accession", "delinquent_30p", "filed"]] = ["a2", True, "2026-12-14"]
    d2.loc[2, ["accession", "special_servicing", "filed"]] = ["b2", False, "2026-12-14"]
    (tmp_path / "events.json").write_text(json.dumps({"events": first}))
    ev = insights.events(d2, today)
    types = {e["type"] for e in ev}
    assert {"Became 30+ days late", "Returned from special servicing", "Sent to special servicing"} <= types


def test_county_detail_wall():
    d = _loans()
    det = insights.county_detail(d, pd.Timestamp("2026-12-15").date())
    assert det["00002"]["wall"]["2026 or past due"] == [30000000, 30000000]
    assert det["00001"]["types"]["OF"][0] == 10000000
    assert det["00001"]["occ_now"] < det["00001"]["occ_issue"]


def test_risk_flags_plain_english():
    from engine.build import risk_flags, _tidy
    healthy = {"dscr": 1.8, "occupancy": 0.95, "occ_at_issue": 0.96, "payment_status_desc": "Current",
               "advances": 500.0, "months_to_maturity": 30.0, "property_type_name": "Office"}
    assert [s for s, _ in risk_flags(healthy)] == []
    bad = dict(healthy, dscr=0.9, occupancy=0.6, delinquent_30p=True, payment_status_desc="90+ days late")
    texts = [t for _, t in risk_flags(bad)]
    assert "90+ days late" in texts and any("DSCR 0.90" in t for t in texts)
    assert any("Occupancy down 36 points" in t for t in texts)
    hotel = dict(healthy, property_type_name="Hotel", occupancy=0.70, occ_at_issue=0.75)
    assert risk_flags(hotel) == []
    assert _tidy("Front Porch Caf??") == "Front Porch Café"
    assert _tidy("Aventura Mall(2)(33)") == "Aventura Mall"


def test_fill_dscr_sources():
    from engine.build import fill_dscr
    d = pd.DataFrame({"cik": ["1"] * 4 + ["2"], "asset_number": ["8", "8", "8", "8", "1"],
                      "property_seq": [0, 1, 2, 3, 0], "dscr": [1.4, np.nan, np.nan, 0.9, np.nan],
                      "dscr_is_recent": [True, False, False, True, False],
                      "noi_recent": [1e6, -5e4, np.nan, 2e5, np.nan]})
    out = fill_dscr(d)
    assert list(out["dscr_source"]) == ["latest", "negative income", "loan-wide", "latest", "not reported"]
    assert out.loc[2, "dscr"] == 1.4 and pd.isna(out.loc[1, "dscr"])

"""CMBS loans from SEC EDGAR (Form ABS-EE, Exhibit 102 asset-level XML).

Every public (SEC-registered) CMBS trust files an ABS-EE each month with one record per
loan and nested property records. We:
  1. read EDGAR's quarterly form index for ABS-EE filings (current + previous quarter),
  2. keep the newest filing per trust (CIK),
  3. classify unknown CIKs once by peeking at the XML namespace (CMBS vs auto, lease...),
  4. download and parse the EX-102 XML for new CMBS filings,
  5. save one gzipped CSV per trust and rebuild a combined property-level table.

SEC fair access: <10 requests/second and a User-Agent with contact details.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from io import BytesIO

import numpy as np
import pandas as pd
from lxml import etree

from ..common import CACHE, DATA, STATE, Http, ensure_dirs, log, read_json, write_csv, write_json

SEC = "https://www.sec.gov"
OUT = DATA / "cmbs"
DEALS = CACHE / "cmbs_deals"  # one file per trust; kept in the Actions cache, not in git
STATE_FILE = STATE / "cmbs_state.json"
CMBS_NS = "absee/cmbs"
STALE_DAYS = 100           # a trust that has not filed for this long is treated as paid off / terminated

FORM_RE = re.compile(r"^(ABS-EE(?:/A)?)\s+(.+?)\s+(\d{3,10})\s+(\d{4}-\d{2}-\d{2})\s+(\S+)\s*$")

# Loan-level and property-level fields we keep (lower-cased local tag name -> column).
LOAN_FIELDS = {
    "assetnumber": "asset_number",
    "reportingperiodbeginningdate": "period_begin",
    "reportingperiodenddate": "period_end",
    "originatorname": "originator",
    "originationdate": "origination_date",
    "originalloanamount": "original_balance",
    "maturitydate": "maturity_date",
    "originalinterestratepercentage": "original_rate",
    "reportperiodinterestratepercentage": "current_rate",
    "interestonlyindicator": "interest_only",
    "balloonindicator": "balloon",
    "numberproperties": "number_properties",
    "modifiedindicator": "modified",
    "reportperiodbeginningscheduleloanbalanceamount": "begin_balance",
    "reportperiodendactualbalanceamount": "end_actual_balance",
    "reportperiodendscheduledloanbalanceamount": "end_scheduled_balance",
    "paidthroughdate": "paid_through_date",
    "nonrecoverabilityindicator": "non_recoverable",
    "totalprincipalinterestadvancedoutstandingamount": "pi_advances",
    "totaltaxesinsuranceadvancesoutstandingamount": "ti_advances",
    "otherexpensesadvancedoutstandingamount": "other_advances",
    "paymentstatusloancode": "payment_status",
    "primaryservicername": "servicer",
    "mostrecentspecialservicertransferdate": "ss_transfer_date",
    "mostrecentmasterservicerreturndate": "ss_return_date",
    "workoutstrategycode": "workout_code",
    "lastmodificationdate": "last_mod_date",
    "modificationcode": "mod_code",
    "postmodificationmaturitydate": "post_mod_maturity",
    "periodicprincipalandinterestpaymentsecuritizationamount": "pi_payment",
}
PROP_FIELDS = {
    "propertyname": "property_name",
    "propertyaddress": "address",
    "propertycity": "city",
    "propertystate": "state",
    "propertyzip": "zip",
    "propertycounty": "county_name",
    "propertytypecode": "property_type",
    "netrentablesquarefeetnumber": "sqft",
    "unitsbedsroomsnumber": "units",
    "yearbuiltnumber": "year_built",
    "valuationsecuritizationamount": "value_at_issue",
    "valuationsecuritizationdate": "value_at_issue_date",
    "mostrecentvaluationamount": "value_recent",
    "mostrecentvaluationdate": "value_recent_date",
    "physicaloccupancysecuritizationpercentage": "occ_at_issue",
    "mostrecentphysicaloccupancypercentage": "occ_recent",
    "propertystatuscode": "property_status",
    "defeasedstatuscode": "defeased_code",
    "debtservicecoveragenetoperatingincomesecuritizationpercentage": "dscr_noi_issue",
    "debtservicecoveragenetcashflowsecuritizationpercentage": "dscr_ncf_issue",
    "mostrecentdebtservicecoveragenetoperatingincomepercentage": "dscr_noi_recent",
    "mostrecentdebtservicecoveragenetcashflowpercentage": "dscr_ncf_recent",
    "mostrecentnetoperatingincomeamount": "noi_recent",
    "mostrecentnetcashflowamount": "ncf_recent",
    "mostrecentrevenueamount": "revenue_recent",
    "netoperatingincomesecuritizationamount": "noi_issue",
    "mostrecentfinancialsenddate": "financials_end",
    "largesttenant": "tenant1",
    "squarefeetlargesttenantnumber": "tenant1_sqft",
    "leaseexpirationlargesttenantdate": "tenant1_lease_exp",
    "secondlargesttenant": "tenant2",
    "squarefeetsecondlargesttenantnumber": "tenant2_sqft",
    "leaseexpirationsecondlargesttenantdate": "tenant2_lease_exp",
    "thirdlargesttenant": "tenant3",
    "squarefeetthirdlargesttenantnumber": "tenant3_sqft",
    "leaseexpirationthirdlargesttenantdate": "tenant3_lease_exp",
}

PROPERTY_TYPES = {
    "MF": "Multifamily", "RT": "Retail", "OF": "Office", "LO": "Hotel", "IN": "Industrial", "WH": "Industrial",
    "MU": "Mixed use", "SS": "Self storage", "HC": "Healthcare", "MH": "Manufactured housing",
    "CH": "Cooperative housing", "SE": "Securities", "ZZ": "Other", "OT": "Other",
}
PAYMENT_STATUS = {
    "0": "Current", "A": "In grace period", "B": "Late, under 30 days", "1": "30-59 days late",
    "2": "60-89 days late", "3": "90+ days late", "4": "Matured, still paying", "5": "Matured, not paying",
    "6": "120+ days late",
}
WORKOUT = {
    "1": "Modification", "2": "Foreclosure", "3": "Bankruptcy", "4": "Extension", "5": "Note sale",
    "6": "Discounted payoff", "7": "REO (lender owns property)", "8": "Resolved", "9": "Pending return to master",
    "10": "Deed in lieu", "11": "Full payoff", "12": "Reps and warranties", "13": "To be determined", "98": "Other",
}


# ---------------------------------------------------------------- EDGAR index

def quarter_of(d: date) -> tuple[int, int]:
    return d.year, (d.month - 1) // 3 + 1


def prev_quarter(y: int, q: int) -> tuple[int, int]:
    return (y - 1, 4) if q == 1 else (y, q - 1)


def parse_form_index(text: str) -> pd.DataFrame:
    rows = []
    for line in text.splitlines():
        if not line.startswith("ABS-EE"):
            continue
        m = FORM_RE.match(line)
        if m:
            form, company, cik, filed, fname = m.groups()
            acc = fname.rsplit("/", 1)[-1].removesuffix(".txt")
            rows.append((form, company.strip(), cik, filed, acc))
    return pd.DataFrame(rows, columns=["form", "company", "cik", "filed", "accession"])


def recent_filings(http: Http, today: date, quarters: int = 2) -> pd.DataFrame:
    y, q = quarter_of(today)
    frames = []
    for _ in range(quarters):
        url = f"{SEC}/Archives/edgar/full-index/{y}/QTR{q}/form.idx"
        r = http.get(url, ok404=True)
        if r is not None:
            frames.append(parse_form_index(r.text))
        y, q = prev_quarter(y, q)
    # EDGAR's quarterly index is rebuilt nightly; add the daily indexes of the last week to catch today's.
    for back in range(0, 7):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        y2, q2 = quarter_of(d)
        url = f"{SEC}/Archives/edgar/daily-index/{y2}/QTR{q2}/form.{d:%Y%m%d}.idx"
        r = http.get(url, ok404=True)
        if r is not None:
            frames.append(parse_form_index(r.text))
    if not frames:
        return pd.DataFrame(columns=["form", "company", "cik", "filed", "accession"])
    df = pd.concat(frames).drop_duplicates("accession")
    return df


def find_ex102(http: Http, cik: str, acc: str) -> str | None:
    base = f"{SEC}/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"
    idx = http.json(f"{base}/index.json", ok404=True)
    if not idx:
        return None
    names = [it["name"] for it in idx.get("directory", {}).get("item", [])]
    xmls = [n for n in names if n.lower().endswith(".xml")]
    pick = [n for n in xmls if "102" in n] or [n for n in xmls if "103" not in n and "index" not in n.lower()]
    return f"{base}/{pick[0]}" if pick else None


def peek_is_cmbs(http: Http, url: str) -> bool:
    r = http.get(url, stream=True, headers={"Range": "bytes=0-4095"})
    head = b""
    for chunk in r.iter_content(4096):
        head += chunk
        if len(head) >= 4096:
            break
    r.close()
    return CMBS_NS.encode() in head


# ---------------------------------------------------------------- XML parsing

def _local(tag) -> str:
    return etree.QName(tag).localname.lower() if isinstance(tag, str) else ""


def parse_ex102(raw: bytes) -> list[dict]:
    """One row per property (loan fields repeated). Loans with no property block get one row."""
    rows: list[dict] = []
    for _, el in etree.iterparse(BytesIO(raw), events=("end",), huge_tree=True, recover=True):
        if _local(el.tag) != "assets":
            continue
        loan: dict = {}
        props: list[dict] = []
        for child in el:
            name = _local(child.tag)
            if name == "property":
                p = {}
                for pc in child:
                    pn = _local(pc.tag)
                    if pn in PROP_FIELDS and pc.text is not None:
                        p[PROP_FIELDS[pn]] = pc.text.strip()
                props.append(p)
            elif name in LOAN_FIELDS and child.text is not None:
                loan[LOAN_FIELDS[name]] = child.text.strip()
        if not props:
            props = [{}]
        for i, p in enumerate(props):
            rows.append({**loan, **p, "property_seq": i, "n_props_reported": len(props)})
        el.clear()
        while el.getprevious() is not None:
            del el.getparent()[0]
    return rows


# ---------------------------------------------------------------- cleaning

DATE_COLS = ["period_begin", "period_end", "origination_date", "maturity_date", "paid_through_date",
             "ss_transfer_date", "ss_return_date", "last_mod_date", "post_mod_maturity", "value_at_issue_date",
             "value_recent_date", "financials_end", "tenant1_lease_exp", "tenant2_lease_exp", "tenant3_lease_exp"]
NUM_COLS = ["original_balance", "original_rate", "current_rate", "number_properties", "begin_balance",
            "end_actual_balance", "end_scheduled_balance", "pi_advances", "ti_advances", "other_advances",
            "pi_payment", "sqft", "units", "year_built", "value_at_issue", "value_recent", "occ_at_issue",
            "occ_recent", "dscr_noi_issue", "dscr_ncf_issue", "dscr_noi_recent", "dscr_ncf_recent", "noi_recent",
            "ncf_recent", "revenue_recent", "noi_issue", "tenant1_sqft", "tenant2_sqft", "tenant3_sqft"]


def _dates(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, format="%m-%d-%Y", errors="coerce")


def _pct(s: pd.Series) -> pd.Series:
    # Occupancy is a fraction (0.95); a few servicers report 95. Normalise to 0-1.
    s = pd.to_numeric(s, errors="coerce")
    return s.where(s <= 1.5, s / 100).where(lambda x: (x >= 0) & (x <= 1.05))


def clean(rows: list[dict], cik: str, deal: str, accession: str, filed: str) -> pd.DataFrame:
    df = pd.DataFrame(rows)
    for c in list(LOAN_FIELDS.values()) + list(PROP_FIELDS.values()):
        if c not in df:
            df[c] = None
    for c in DATE_COLS:
        df[c] = _dates(df[c])
    for c in NUM_COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    df["occ_at_issue"] = _pct(df["occ_at_issue"])
    df["occ_recent"] = _pct(df["occ_recent"])
    df["cik"] = str(int(cik))
    df["deal"] = deal
    df["accession"] = accession
    df["filed"] = filed
    return df


def derive(df: pd.DataFrame, asof: pd.Timestamp | None = None) -> pd.DataFrame:
    """Add balance allocation, distress flags and a CREFC-style watchlist proxy."""
    df = df.copy()
    ref = df["period_end"].fillna(asof if asof is not None else pd.Timestamp.today().normalize())

    loan_bal = df["end_actual_balance"].fillna(df["end_scheduled_balance"])
    # Split a multi-property loan's balance across its properties by value at issue (else evenly).
    key = ["cik", "asset_number"]
    val = df["value_at_issue"].where(df["value_at_issue"] > 0)
    vsum = val.groupby([df[k] for k in key]).transform("sum")
    n = df.groupby(key)["property_seq"].transform("count")
    share = np.where(vsum > 0, val / vsum, 1.0 / n)
    share = pd.Series(share, index=df.index).fillna(1.0 / n)
    df["balance"] = loan_bal * share
    df["property_type_name"] = df["property_type"].map(PROPERTY_TYPES).fillna("Other")

    df["maturity_effective"] = df["post_mod_maturity"].where(df["post_mod_maturity"].notna(), df["maturity_date"])
    df["months_to_maturity"] = ((df["maturity_effective"] - ref).dt.days / 30.44).round(1)

    df["dscr"] = df["dscr_ncf_recent"].fillna(df["dscr_noi_recent"])
    df["dscr_is_recent"] = df["dscr"].notna()
    df["dscr"] = df["dscr"].fillna(df["dscr_ncf_issue"]).fillna(df["dscr_noi_issue"])
    df.loc[(df["dscr"] <= 0) | (df["dscr"] > 50), "dscr"] = np.nan
    df["occupancy"] = df["occ_recent"].fillna(df["occ_at_issue"])
    df["financials_age_months"] = ((ref - df["financials_end"]).dt.days / 30.44).round(1)

    ps = df["payment_status"].astype(str).str.strip().str.upper()
    df["payment_status_desc"] = ps.map(PAYMENT_STATUS)
    df["delinquent_30p"] = ps.isin(["1", "2", "3", "5", "6"])
    df["matured_unpaid"] = ps.isin(["4", "5"]) | ((df["months_to_maturity"] < 0) & (loan_bal > 0))
    t, rtn = df["ss_transfer_date"], df["ss_return_date"]
    df["special_servicing"] = t.notna() & (rtn.isna() | (rtn < t))
    df["ever_special_serviced"] = t.notna()
    wc = df["workout_code"].astype(str).str.strip()
    df["workout_desc"] = wc.map(WORKOUT)
    pstat = df["property_status"].astype(str).str.strip()
    df["foreclosure_or_reo"] = pstat.isin(["1", "2"]) | wc.isin(["2", "7", "10"])
    df["defeased"] = pstat.eq("3") | df["defeased_code"].astype(str).str.upper().eq("F")
    df["active"] = (loan_bal > 0) & ~df["defeased"]
    df["advances"] = df[["pi_advances", "ti_advances", "other_advances"]].fillna(0).sum(axis=1)

    # Watchlist proxy, modelled on the CREFC servicer watchlist triggers.
    big_tenant = (df["tenant1_sqft"] / df["sqft"]).where(df["sqft"] > 0) >= 0.30
    t1_exp_m = (df["tenant1_lease_exp"] - ref).dt.days / 30.44
    occ_drop = (df["occ_at_issue"] - df["occ_recent"]) / df["occ_at_issue"]
    reasons = {
        "dscr_below_1.10": df["dscr"] < 1.10,
        "occupancy_below_80": df["occupancy"] < 0.80,
        "occupancy_down_20pct": occ_drop >= 0.20,
        "big_tenant_lease_ends_12m": big_tenant & t1_exp_m.between(-1, 12),
        "matures_within_6m": df["months_to_maturity"].between(-1, 6),
        "servicer_advances": df["advances"] > 0,
        "late_payment": ps.isin(["A", "B"]),
        "loan_modified": df["mod_code"].notna() & df["last_mod_date"].notna(),
    }
    df["watchlist_reasons"] = ""
    for name, mask in reasons.items():
        m = mask.fillna(False)
        df.loc[m, "watchlist_reasons"] += name + ";"
    df["watchlist_reasons"] = df["watchlist_reasons"].str.rstrip(";")
    df["watchlist_proxy"] = df["watchlist_reasons"] != ""

    df["distressed"] = df["delinquent_30p"] | df["special_servicing"] | df["foreclosure_or_reo"] | (
        df["matured_unpaid"] & df["active"])
    # Same building can sit in several trusts (split "pari passu" notes). Key for counting buildings.
    nm = df["property_name"].fillna("").str.lower().str.replace(r"[^a-z0-9]", "", regex=True)
    df["property_key"] = nm.str[:40] + "|" + df["zip"].fillna("").astype(str).str[:5]
    return df


KEEP = ["cik", "deal", "accession", "filed", "asset_number", "property_seq", "property_name", "address", "city",
        "state", "zip", "county_name", "fips", "fips_method", "property_type", "property_type_name", "sqft",
        "units", "year_built", "originator", "servicer", "origination_date", "original_balance", "balance",
        "current_rate", "maturity_date", "maturity_effective", "months_to_maturity", "interest_only", "dscr",
        "dscr_is_recent", "dscr_ncf_issue", "occupancy", "occ_at_issue", "financials_end",
        "financials_age_months", "noi_recent", "noi_issue", "value_at_issue", "value_recent", "value_recent_date",
        "payment_status", "payment_status_desc", "delinquent_30p", "matured_unpaid", "special_servicing",
        "ever_special_serviced", "ss_transfer_date", "ss_return_date", "workout_code", "workout_desc",
        "foreclosure_or_reo", "defeased", "non_recoverable", "advances", "modified", "last_mod_date",
        "tenant1", "tenant1_sqft", "tenant1_lease_exp", "tenant2", "tenant3", "watchlist_proxy",
        "watchlist_reasons", "distressed", "active", "property_key", "period_end"]


# ---------------------------------------------------------------- run

def run(http: Http | None = None, matcher=None, today: date | None = None, max_new: int | None = None) -> dict:
    http = http or Http(min_interval=0.12)  # ~8 requests/second, under SEC's 10/s limit
    today = today or date.today()
    ensure_dirs(DEALS, CACHE / "cmbs")
    state = read_json(STATE_FILE, {"cik_class": {}, "latest": {}})
    filings = recent_filings(http, today)
    log.info("ABS-EE filings in index window: %d", len(filings))
    if filings.empty:
        return {"new": 0}
    newest = filings.sort_values(["filed", "accession"]).drop_duplicates("cik", keep="last")

    done = 0
    for f in newest.itertuples():
        cik = str(int(f.cik))
        cls = state["cik_class"].get(cik)
        if cls == "other":
            continue
        if state["latest"].get(cik, {}).get("accession") == f.accession and (DEALS / f"{cik}.csv.gz").exists():
            continue
        if max_new is not None and done >= max_new:
            break
        try:
            url = find_ex102(http, cik, f.accession)
            if not url:
                log.warning("no EX-102 in %s %s", f.company, f.accession)
                continue
            if cls is None:
                is_cmbs = peek_is_cmbs(http, url)
                state["cik_class"][cik] = "cmbs" if is_cmbs else "other"
                if not is_cmbs:
                    continue
            raw = http.get(url).content
            rows = parse_ex102(raw)
            if not rows:
                log.warning("empty EX-102 %s", url)
                continue
            df = clean(rows, cik, f.company, f.accession, f.filed)
            if matcher is not None:
                res = [matcher.match(c, s, z, ci) for c, s, z, ci in
                       zip(df["county_name"], df["state"], df["zip"], df["city"])]
                df["fips"] = [r[0] for r in res]
                df["fips_method"] = [r[1] for r in res]
            df = derive(df)
            write_csv(df[[c for c in KEEP if c in df]], DEALS / f"{cik}.csv.gz")
            state["latest"][cik] = {"accession": f.accession, "filed": f.filed, "deal": f.company,
                                    "loans": int(df["asset_number"].nunique()), "url": url}
            done += 1
            if done % 25 == 0:
                log.info("processed %d CMBS filings", done)
                write_json(STATE_FILE, state)
        except Exception as e:
            log.exception("failed on %s %s: %s", f.company, f.accession, e)
    write_json(STATE_FILE, state)
    combined = combine(state, today)
    return {"new": done, "deals": int(combined["cik"].nunique()) if len(combined) else 0,
            "properties": int(len(combined))}


def combine(state: dict, today: date) -> pd.DataFrame:
    """Stack all live trusts into data/cmbs/properties_latest.csv.gz."""
    cutoff = (today - timedelta(days=STALE_DAYS)).isoformat()
    frames = []
    for cik, info in state["latest"].items():
        p = DEALS / f"{cik}.csv.gz"
        if not p.exists() or info.get("filed", "") < cutoff:
            continue
        frames.append(pd.read_csv(p, dtype={"fips": str, "zip": str, "cik": str, "payment_status": str,
                                            "workout_code": str}, low_memory=False))
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    write_csv(df, OUT / "properties_latest.csv.gz")
    log.info("CMBS combined: %d property rows from %d trusts", len(df), df["cik"].nunique())
    return df


def load_latest() -> pd.DataFrame:
    p = OUT / "properties_latest.csv.gz"
    if not p.exists():
        # Not in git: rebuild from the per-trust files in the download cache (runs that skip CMBS need this).
        state = read_json(STATE_FILE, None)
        if not state or combine(state, date.today()).empty:
            log.warning("no CMBS property file and no cached trust files; CMBS layer left empty")
            return pd.DataFrame()
    df = pd.read_csv(p, dtype={"fips": str, "zip": str, "cik": str, "payment_status": str, "workout_code": str},
                     low_memory=False)
    for c in ("delinquent_30p", "matured_unpaid", "special_servicing", "foreclosure_or_reo", "defeased",
              "watchlist_proxy", "distressed", "active", "dscr_is_recent", "ever_special_serviced"):
        if c in df:
            df[c] = df[c].astype(str).str.lower().eq("true")
    return df

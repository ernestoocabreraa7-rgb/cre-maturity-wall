from pathlib import Path

import pandas as pd
import pytest

from engine.geo import CountyMatcher
from engine.sources import cmbs, fdic, jobs, permits

FX = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def matcher():
    c = pd.read_csv(FX / "counties.csv", dtype={"fips": str})
    return CountyMatcher(c, {"94301": "06085", "06604": "09001", "20852": "24031"})


@pytest.mark.parametrize("county,state,zip_,city,expected", [
    ("Santa Clara", "CA", None, None, "06085"),
    ("SANTA CLARA COUNTY", "California", None, None, "06085"),
    ("Saint Louis", "MO", None, None, "29189"),
    ("St. Louis City", "MO", None, None, "29510"),
    ("Baltimore City", "MD", None, None, "24510"),
    ("Baltimore", "MD", None, None, "24005"),
    ("Richmond City", "VA", None, None, "51760"),
    ("Richmond", "VA", None, None, "51159"),
    ("Miami Dade", "FL", None, None, "12086"),
    ("Dona Ana", "NM", None, None, "35013"),
    ("Orleans", "LA", None, None, "22071"),
    ("Anchorage", "AK", None, None, "02020"),
    ("Manhattan", "NY", None, None, "36061"),
    ("Kings / Queens", "NY", None, None, "36047"),
    ("Fairfield", "CT", None, "Stamford", "09190"),
    ("Fairfield", "CT", None, "Bridgeport", "09120"),
    (None, "DC", None, None, "11001"),
    ("", "CA", "94301", None, "06085"),
    ("Not A County", "CA", "94301-1234", None, "06085"),
])
def test_matcher(matcher, county, state, zip_, city, expected):
    assert matcher.match(county, state, zip_, city)[0] == expected


def test_zip_wrong_state_rejected(matcher):
    assert matcher.match("Nowhere", "TX", "94301")[0] is None


def test_form_index():
    text = """Form Type   Company Name                                                  CIK         Date Filed  File Name
---------------------------------------------------------------------------------------------------------------------------------------------
ABS-EE            Benchmark 2018-B8 Mortgage Trust                              1758901     2026-04-24  edgar/data/1758901/0001888524-26-008445.txt
10-D              Benchmark 2018-B8 Mortgage Trust                              1758901     2026-04-24  edgar/data/1758901/0001888524-26-008444.txt
ABS-EE/A          Some Auto Trust 2024-1                                        1999999     2026-04-25  edgar/data/1999999/0001999999-26-000001.txt
"""
    df = cmbs.parse_form_index(text)
    assert list(df["cik"]) == ["1758901", "1999999"]
    assert df.iloc[0]["accession"] == "0001888524-26-008445"


def test_cmbs_parse_and_derive(matcher):
    rows = cmbs.parse_ex102((FX / "exh_102.xml").read_bytes())
    assert len(rows) == 4  # loan 2 has two properties
    df = cmbs.clean(rows, "1758901", "Test Trust", "acc", "2026-12-14")
    res = [matcher.match(c, s, z, ci) for c, s, z, ci in zip(df["county_name"], df["state"], df["zip"], df["city"])]
    df["fips"] = [r[0] for r in res]
    df = cmbs.derive(df)
    a = df[df["asset_number"] == "1"].iloc[0]
    assert a["fips"] == "06085"
    assert a["balance"] == 48_000_000
    assert a["dscr"] == pytest.approx(0.56) and a["dscr_is_recent"]
    assert a["occupancy"] == pytest.approx(0.60)
    assert a["delinquent_30p"] and a["special_servicing"] and a["distressed"]
    assert "dscr_below_1.10" in a["watchlist_reasons"]
    assert "big_tenant_lease_ends_12m" in a["watchlist_reasons"]
    assert "matures_within_6m" in a["watchlist_reasons"]
    assert "occupancy_down_20pct" in a["watchlist_reasons"]
    b = df[df["asset_number"] == "2"].sort_values("property_seq")
    assert list(b["fips"]) == ["29189", "29510"]
    assert list(b["balance"]) == [15_000_000, 5_000_000]  # split by value at issue
    assert not b["special_servicing"].any()  # returned to master servicer
    assert b["ever_special_serviced"].all()
    c = df[df["asset_number"] == "3"].iloc[0]
    assert c["defeased"] and not c["active"] and c["fips"] == "36061"


def test_build_cmbs_county(matcher):
    from engine import build
    rows = cmbs.parse_ex102((FX / "exh_102.xml").read_bytes())
    df = cmbs.clean(rows, "1", "T", "a", "2026-12-14")
    res = [matcher.match(c, s, z, ci) for c, s, z, ci in zip(df["county_name"], df["state"], df["zip"], df["city"])]
    df["fips"] = [r[0] for r in res]
    df = cmbs.derive(df)
    c = build.cmbs_county(df).set_index("fips")
    assert c.loc["06085", "cmbs_share_distressed"] == 1.0
    assert c.loc["06085", "cmbs_bal_office"] == 48_000_000
    assert "36061" not in c.index  # defeased only
    t = build.top_loans(df)
    assert t["06085"][0]["property_name"] == "590 Middlefield Office"


def test_bps_parse():
    text = (
        "Survey,FIPS,FIPS,Region,Division,County,,1-unit,,,2-units,,,3-4 units,,,5+ units,,,1-unit rep\n"
        "Date,State,County,Code,Code,Name,Bldgs,Units,Value,Bldgs,Units,Value,Bldgs,Units,Value,Bldgs,Units,Value\n"
        " \n"
        "202610,12,086,3,5,Miami-Dade County,100,100,30000000,2,4,800000,1,3,500000,10,1354,200000000,"
        "90,90,1,1,1,1,1,1,1,9,1300,1\n"
    )
    df = permits.parse_bps(text)
    r = df.iloc[0]
    assert r["fips"] == "12086" and r["u5p_units"] == 1354 and r["u1_units"] == 100


def test_laus_parse():
    text = (
        "  LAUS Code    |State |County | Area Title | Period | Civilian Labor Force | Employed | Unemployed | Rate\n"
        " CN0100100000000   | 01  | 001  | Autauga County, AL   | Oct-25   |  26,862  |  26,182 |  680 |  2.5 \n"
        " CN0100100000000   | 01  | 001  | Autauga County, AL   | Oct-26(p)   |  27,000  |  26,100 |  900 |  3.3 \n"
    )
    df = jobs.parse_laus(text)
    assert len(df) == 2 and df["fips"].iloc[0] == "01001"
    assert df["unemp_rate"].iloc[1] == 3.3 and df["preliminary"].iloc[1]


def test_qcew_parse():
    csv = (
        "area_fips,own_code,industry_code,agglvl_code,size_code,year,qtr,disclosure_code,qtrly_estabs,"
        "month1_emplvl,month2_emplvl,month3_emplvl,total_qtrly_wages,avg_wkly_wage,oty_month3_emplvl_chg,"
        "oty_month3_emplvl_pct_chg\n"
        '"06085","5","1024","73","0","2026","1","","9000","200000","200000","201000","1","3000","3000","1.5"\n'
        '"06000","5","1024","53","0","2026","1","","9000","1","1","1","1","1","1","1"\n'
        '"01001","5","1024","73","0","2026","1","N","5","0","0","0","0","0","0","0"\n'
        '"06085","0","1024","73","0","2026","1","","1","1","1","1","1","1","1","1"\n'
    ).encode()
    df = jobs.parse_qcew(csv, "5")
    assert list(df["fips"]) == ["06085", "01001"]
    assert df.iloc[0]["month3_emplvl"] == 201000
    assert pd.isna(df.iloc[1]["month3_emplvl"])


def test_fdic_metrics_and_allocation():
    fin = pd.DataFrame([
        dict(CERT=1, NAME="Local Bank", ASSET=2_000_000, RBCT1J=150_000, LNATRES=20_000, EQTOT=170_000,
             LNLSGR=1_500_000, LNRECONS=200_000, LNREMULT=150_000, LNRENRES=300_000, LNRENROW=100_000,
             LNRENROT=200_000, P3RENROT=5_000, NARENROT=12_000, P9REMULT=3_000),
        dict(CERT=2, NAME="Mega Bank", ASSET=500_000_000, RBCT1J=40_000_000, LNATRES=5_000_000,
             EQTOT=45_000_000, LNRECONS=1_000_000, LNREMULT=2_000_000, LNRENRES=5_000_000, LNRENROW=2_000_000,
             LNRENROT=3_000_000),
    ])
    for c in fdic.FIN_FIELDS:
        if c not in fin:
            fin[c] = None
    prior = pd.DataFrame([dict(CERT=1, REPDTE="20250930", LNRECONS=150_000, LNREMULT=150_000, LNRENRES=250_000,
                               LNRENROW=100_000, LNRENROT=150_000)])
    b = fdic.bank_metrics(fin, prior).set_index("CERT")
    assert b.loc[1, "cre_conc_pct"] == pytest.approx(550_000 / 170_000 * 100)
    assert b.loc[1, "flag_cre_300"] and b.loc[1, "flag_constr_100"]
    assert b.loc[1, "cre_noncurrent_rate"] == pytest.approx(15_000 / 650_000)
    assert b.loc[1, "cre_growth_yoy"] == pytest.approx(550_000 / 450_000 - 1)
    assert b.loc[2, "big_bank"]
    sod = pd.DataFrame([
        dict(CERT=1, STCNTYBR=6085, DEPSUMBR=750), dict(CERT=1, STCNTYBR=6059, DEPSUMBR=250),
        dict(CERT=2, STCNTYBR=6085, DEPSUMBR=1000),
    ])
    c = fdic.allocate(b.reset_index(), sod).set_index("fips")
    assert c.loc["06085", "bank_local_cre_alloc_k"] == pytest.approx(650_000 * 0.75)
    assert c.loc["06085", "bank_local_deposit_share"] == pytest.approx(750 / 1750)
    assert c.loc["06085", "bank_all_dep_share_cre_300"] == pytest.approx(750 / 1750)
    assert c.loc["06059", "bank_local_cre_noncurrent_rate"] == pytest.approx(15_000 / 650_000)

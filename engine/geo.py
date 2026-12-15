"""County reference list and matching of county names / ZIP codes to 5-digit FIPS codes.

Master list: Census Gazetteer counties (2024 or newer). It uses Connecticut's nine
planning regions (FIPS 09110-09190), which is what Census, BLS and FDIC publish now.
"""
from __future__ import annotations

import io
import re
import unicodedata
import zipfile

import pandas as pd

from .common import CACHE, DATA, Http, ensure_dirs, log, write_csv

REF = DATA / "reference"
COUNTIES_CSV = REF / "counties.csv"
ZIP_CSV = REF / "zip_county.csv"

GAZ_URLS = [
    "https://www2.census.gov/geo/docs/maps-data/data/gazetteer/{y}_Gazetteer/{y}_Gaz_counties_national.zip".format(y=y)
    for y in (2025, 2024, 2023)
]
ZCTA_REL_URL = "https://www2.census.gov/geo/docs/maps-data/data/rel2020/zcta520/tab20_zcta520_county20_natl.txt"

# Connecticut: old counties (still used in loan files and ZIP crosswalks) -> planning regions.
CT_LEGACY = {
    "09001": "09190",  # Fairfield -> Western CT (Stamford, Norwalk, Danbury); Bridgeport area overridden below
    "09003": "09110",  # Hartford -> Capitol
    "09005": "09160",  # Litchfield -> Northwest Hills
    "09007": "09130",  # Middlesex -> Lower CT River Valley
    "09009": "09170",  # New Haven -> South Central
    "09011": "09180",  # New London -> Southeastern
    "09013": "09110",  # Tolland -> Capitol
    "09015": "09150",  # Windham -> Northeastern
}
CT_CITY = {
    **{c: "09120" for c in ("bridgeport", "stratford", "fairfield", "trumbull", "shelton", "monroe", "easton")},
    **{c: "09140" for c in ("waterbury", "naugatuck", "ansonia", "derby", "seymour", "beacon falls", "oxford",
                           "southbury", "middlebury", "wolcott", "prospect", "cheshire", "watertown",
                           "thomaston", "bristol", "plymouth", "woodbury")},
}
CT_LEGACY_NAMES = {"fairfield": "09001", "hartford": "09003", "litchfield": "09005", "middlesex": "09007",
                   "newhaven": "09009", "newlondon": "09011", "tolland": "09013", "windham": "09015"}

STATE_FIPS = {
    "AL": "01", "AK": "02", "AZ": "04", "AR": "05", "CA": "06", "CO": "08", "CT": "09", "DE": "10", "DC": "11",
    "FL": "12", "GA": "13", "HI": "15", "ID": "16", "IL": "17", "IN": "18", "IA": "19", "KS": "20", "KY": "21",
    "LA": "22", "ME": "23", "MD": "24", "MA": "25", "MI": "26", "MN": "27", "MS": "28", "MO": "29", "MT": "30",
    "NE": "31", "NV": "32", "NH": "33", "NJ": "34", "NM": "35", "NY": "36", "NC": "37", "ND": "38", "OH": "39",
    "OK": "40", "OR": "41", "PA": "42", "RI": "44", "SC": "45", "SD": "46", "TN": "47", "TX": "48", "UT": "49",
    "VT": "50", "VA": "51", "WA": "53", "WV": "54", "WI": "55", "WY": "56", "PR": "72", "GU": "66", "VI": "78",
    "AS": "60", "MP": "69",
}
STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "districtofcolumbia": "DC", "florida": "FL", "georgia": "GA",
    "hawaii": "HI", "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD", "massachusetts": "MA",
    "michigan": "MI", "minnesota": "MN", "mississippi": "MS", "missouri": "MO", "montana": "MT",
    "nebraska": "NE", "nevada": "NV", "newhampshire": "NH", "newjersey": "NJ", "newmexico": "NM",
    "newyork": "NY", "northcarolina": "NC", "northdakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhodeisland": "RI", "southcarolina": "SC", "southdakota": "SD",
    "tennessee": "TN", "texas": "TX", "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "westvirginia": "WV", "wisconsin": "WI", "wyoming": "WY", "puertorico": "PR",
}
FIPS_STATE = {v: k for k, v in STATE_FIPS.items()}

_SUFFIXES = ("cityandborough", "censusarea", "municipality", "municipio", "borough", "parish", "county", "cnty", "co")
# New York City boroughs are often given by borough name.
NYC = {"manhattan": "36061", "newyork": "36061", "newyorkcity": "36061", "brooklyn": "36047", "kings": "36047",
       "queens": "36081", "bronx": "36005", "thebronx": "36005", "statenisland": "36085", "richmond": "36085"}


def _ascii(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()


def norm_name(s: str) -> str:
    s = _ascii(str(s)).lower().strip()
    s = re.sub(r"\b(saint|ste?)\.?\s", "st ", s)
    s = re.sub(r"[^a-z0-9]", "", s)
    return s


def strip_suffix(key: str) -> str:
    for suf in _SUFFIXES:
        if key.endswith(suf) and len(key) > len(suf) + 1:
            return key[: -len(suf)]
    return key


def state_code(s) -> str | None:
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return None
    s = str(s).strip()
    if s.upper() in STATE_FIPS:
        return s.upper()
    return STATE_NAMES.get(norm_name(s))


# ---------------------------------------------------------------- reference downloads

def load_counties(http: Http | None = None) -> pd.DataFrame:
    """fips, state, name, lat, lon, land_sqmi. Cached in data/reference/counties.csv."""
    if COUNTIES_CSV.exists():
        return pd.read_csv(COUNTIES_CSV, dtype={"fips": str})
    http = http or Http()
    last_err = None
    for url in GAZ_URLS:
        try:
            r = http.get(url, ok404=True)
            if r is None:
                continue
            zf = zipfile.ZipFile(io.BytesIO(r.content))
            name = [n for n in zf.namelist() if n.endswith(".txt")][0]
            df = pd.read_csv(zf.open(name), sep="\t", dtype=str, encoding="latin-1")
            df.columns = [c.strip() for c in df.columns]
            out = pd.DataFrame({
                "fips": df["GEOID"].str.zfill(5),
                "state": df["USPS"],
                "name": df["NAME"],
                "lat": pd.to_numeric(df["INTPTLAT"], errors="coerce"),
                "lon": pd.to_numeric(df["INTPTLONG"].str.strip(), errors="coerce"),
                "land_sqmi": pd.to_numeric(df["ALAND_SQMI"], errors="coerce"),
            })
            write_csv(out, COUNTIES_CSV)
            log.info("county list from %s: %d counties", url, len(out))
            return out
        except Exception as e:  # try the next vintage
            last_err = e
            log.warning("gazetteer %s failed: %s", url, e)
    raise RuntimeError(f"could not load county list: {last_err}")


def load_zip_county(http: Http | None = None) -> dict[str, str]:
    """ZIP (ZCTA) -> county FIPS, picking the county holding most of the ZIP's land."""
    if not ZIP_CSV.exists():
        http = http or Http()
        raw = CACHE / "reference" / "zcta_county.txt"
        http.cached(ZCTA_REL_URL, raw)
        df = pd.read_csv(raw, sep="|", dtype=str, encoding="latin-1")
        df = df.dropna(subset=["GEOID_ZCTA5_20", "GEOID_COUNTY_20"])
        df["part"] = pd.to_numeric(df["AREALAND_PART"], errors="coerce").fillna(0)
        df = df.sort_values("part", ascending=False).drop_duplicates("GEOID_ZCTA5_20")
        out = pd.DataFrame({"zip": df["GEOID_ZCTA5_20"].str.zfill(5), "fips": df["GEOID_COUNTY_20"].str.zfill(5)})
        out["fips"] = out["fips"].map(lambda f: CT_LEGACY.get(f, f))
        write_csv(out.sort_values("zip"), ZIP_CSV)
    df = pd.read_csv(ZIP_CSV, dtype=str)
    return dict(zip(df["zip"], df["fips"]))


# ---------------------------------------------------------------- matcher

class CountyMatcher:
    """Turn (county name, state, zip, city) into a 5-digit FIPS code.

    Order: county name within state -> ZIP crosswalk -> single-county states (DC).
    Returns (fips, method) where method is 'name', 'zip', 'state' or None.
    """

    def __init__(self, counties: pd.DataFrame, zip_county: dict[str, str] | None = None):
        self.zip_county = zip_county or {}
        self.full: dict[tuple[str, str], str] = {}
        self.base: dict[tuple[str, str], str] = {}
        self.by_state: dict[str, list[str]] = {}
        self.valid = set(counties["fips"])
        for f, st, nm in zip(counties["fips"], counties["state"], counties["name"]):
            self.by_state.setdefault(st, []).append(f)
            key = norm_name(nm)
            self.full[(st, key)] = f
            b = strip_suffix(key)
            if key.endswith("city") and not key.endswith("county"):
                # Independent city (VA, MD, MO, NV): only claim the bare name if no county has it.
                b2 = key[:-4]
                self.base.setdefault((st, b2), f)
            else:
                self.base[(st, b)] = f
        # Counties win over independent cities for bare names: re-assert counties.
        for f, st, nm in zip(counties["fips"], counties["state"], counties["name"]):
            key = norm_name(nm)
            if not key.endswith("city"):
                self.base[(st, strip_suffix(key))] = f

    def by_name(self, name, st: str) -> str | None:
        if name is None or (isinstance(name, float) and pd.isna(name)) or not str(name).strip():
            return None
        raw = str(name)
        # Multi-county strings ("Kings / Queens", "Dallas and Tarrant"): use the first.
        first = re.split(r"\s*(?:/|;|&|,|\band\b)\s*", raw, maxsplit=1)[0] or raw
        for cand in (raw, first):
            key = norm_name(cand)
            if not key:
                continue
            if st == "NY" and key in NYC:
                return NYC[key]
            if st == "CT":
                legacy = CT_LEGACY_NAMES.get(strip_suffix(key))
                if legacy:
                    return CT_LEGACY[legacy]
            for k in (key, strip_suffix(key)):
                f = self.full.get((st, k)) or self.base.get((st, k))
                if f:
                    return f
            # "St Louis City" style
            if key.endswith("city"):
                f = self.full.get((st, key)) or self.base.get((st, key[:-4]))
                if f:
                    return f
        return None

    def match(self, county=None, state=None, zip_code=None, city=None) -> tuple[str | None, str | None]:
        st = state_code(state)
        if st == "CT" and city is not None and isinstance(city, str):
            c = city.strip().lower()
            if c in CT_CITY:
                return CT_CITY[c], "name"
        if st:
            f = self.by_name(county, st)
            if f:
                return f, "name"
        z = None
        if zip_code is not None and not (isinstance(zip_code, float) and pd.isna(zip_code)):
            z = re.sub(r"\D", "", str(zip_code))[:5]
            if len(z) == 4:
                z = "0" + z
        if z and len(z) == 5 and z in self.zip_county:
            f = self.zip_county[z]
            # Guard against ZIP typos that jump states.
            if not st or FIPS_STATE.get(f[:2]) == st:
                return f, "zip"
        if st and len(self.by_state.get(st, [])) == 1:
            return self.by_state[st][0], "state"
        return None, None


def get_matcher(http: Http | None = None) -> CountyMatcher:
    ensure_dirs(REF)
    counties = load_counties(http)
    try:
        zips = load_zip_county(http)
    except Exception as e:
        log.warning("ZIP crosswalk unavailable (%s); matching on names only", e)
        zips = {}
    return CountyMatcher(counties, zips)

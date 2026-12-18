"""New York State (outside New York City): foreclosure auctions from published notices of sale.

New York forecloses through the Supreme Court; each auction is advertised as a "Notice of Sale"
in a local newspaper for four weeks. Column's public-notice search (nypublicnotices.com) indexes
those papers statewide (Journal News, Buffalo News, Times Herald-Record, Post-Star, ...), with
the notice type "Foreclosure Sale". Each notice names the court, parties, index number, auction
date and place, premises address, section/block/lot, referee and approximate judgment.

The court's own auction calendars sit behind a "verify you are human" check, so they aren't read.
Property class, owner and value come from the NYS tax parcel layer (38 counties publish it;
Nassau and a few upstate counties don't, so those stay "needs review" unless the notice is clear).
"""
from __future__ import annotations

import logging
import re
import time
from datetime import date, datetime

from .common import CLASS_LABELS, Http, arcgis_query, centroid, is_entity, money, norm_street, slim_geometry

log = logging.getLogger(__name__)

SEARCH = "https://api.column.us/v1/column/default/search/public-notices"
NOTICE_PAGE = "https://newyork.column.us/search?noticeId="
PARCELS = "https://nysgeohub.ny.gov/arcgis/rest/services/Parcels/NYS_Tax_Parcels_Public/FeatureServer/1/query"
NYC = {"NEW YORK", "KINGS", "QUEENS", "BRONX", "RICHMOND", "MANHATTAN", "BROOKLYN", "STATEN ISLAND"}
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"

PARCEL_FIELDS = ("COUNTY_NAME,MUNI_NAME,CITYTOWN_NAME,PARCEL_ADDR,PRINT_KEY,SBL,SWIS_SBL_ID,LOC_ST_NBR,LOC_STREET,LOC_ZIP,"
                 "PROP_CLASS,LAND_AV,TOTAL_AV,FULL_MARKET_VAL,YR_BLT,SQ_FT,ACRES,CALC_ACRES,GFA,BLDG_STYLE_DESC,USED_AS_DESC,"
                 "PRIMARY_OWNER,ADD_OWNER,MAIL_ADDR,PO_BOX,MAIL_CITY,MAIL_STATE,MAIL_ZIP")


def fetch_notices(http: Http, days: int = 75, page_size: int = 100, max_pages: int = 40) -> list[dict]:
    now = int(time.time() * 1000)
    out, page = [], 1
    while page <= max_pages:
        body = {"search": "", "allFilters": [{"publishedtimestamp": {"from": now - days * 86400000, "to": now}},
                                             {"state": ["New York"]}, {"noticetype": ["Foreclosure Sale"]}],
                "noneFilters": [], "sort": [{"publishedtimestamp": "desc"}], "pageSize": page_size, "current": page,
                "isDemo": False}
        for attempt in range(3):
            try:
                r = http.s.post(SEARCH, json=body, headers={"origin": "https://newyork.column.us"}, timeout=60)
                r.raise_for_status()
                d = r.json()
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    raise
                log.warning("Column search page %d failed (%s); retrying", page, e)
                time.sleep(3 * (attempt + 1))
        out += d.get("results", [])
        pg = d.get("page") or {}
        if page >= (pg.get("total_pages") or 0):
            break
        page += 1
        time.sleep(0.4)
    return out


def _date(s: str) -> str | None:
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", re.sub(r"\s+", " ", s or "")).strip(" ,.")
    for fmt in ("%B %d, %Y", "%B %d %Y", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("“", '"').replace("”", '"')).strip(" ,.;")


COUNTIES = ["Albany", "Allegany", "Broome", "Cattaraugus", "Cayuga", "Chautauqua", "Chemung", "Chenango", "Clinton",
            "Columbia", "Cortland", "Delaware", "Dutchess", "Erie", "Essex", "Franklin", "Fulton", "Genesee", "Greene",
            "Hamilton", "Herkimer", "Jefferson", "Lewis", "Livingston", "Madison", "Monroe", "Montgomery", "Nassau",
            "Niagara", "Oneida", "Onondaga", "Ontario", "Orange", "Orleans", "Oswego", "Otsego", "Putnam", "Rensselaer",
            "Rockland", "St. Lawrence", "Saint Lawrence", "Saratoga", "Schenectady", "Schoharie", "Schuyler", "Seneca",
            "Steuben", "Suffolk", "Sullivan", "Tioga", "Tompkins", "Ulster", "Warren", "Washington", "Wayne",
            "Westchester", "Wyoming", "Yates", "New York", "Kings", "Queens", "Bronx", "Richmond"]
_CTY = "|".join(re.escape(c) for c in sorted(COUNTIES, key=len, reverse=True))


def parse_notice(text: str) -> dict:
    t = re.sub(r"[ \t]+", " ", text or "")
    flat = _clean(t)
    out: dict = {}
    m = re.search(r"COUNTY OF\s+(" + _CTY + r")\b\s*[,.:]?\s*(.*?)\s*,?\s*Plaintiffs?\s*[,.]?\s*(?:-?\s*against\s*-?|vs?\.?|v\.)\s*(.+?)\s*,?\s*Defendants?\b", flat, re.I)
    if m:
        out["county"] = m.group(1).title().replace("Saint ", "St. ")
        out["plaintiff"] = _clean(m.group(2))
        out["defendant"] = _clean(re.sub(r"\(s\)$", "", m.group(3)))
    else:
        m = re.search(r"COUNTY OF\s+(" + _CTY + r")\b", flat, re.I) or re.search(r"^\s*(" + _CTY + r")\s+COUNTY\b", t.strip(), re.I)
        if m:
            out["county"] = m.group(1).title().replace("Saint ", "St. ")
    if not out.get("plaintiff"):
        m = re.search(r"wherein\s+(.+?)\s+(?:is|are)\s+the\s+Plaintiffs?\s+and\s+(.+?)\s+(?:is|are)\s+the\s+Defendant", flat, re.I) or \
            re.search(r"COUNTY OF\s+(?:" + _CTY + r")\b\s*[,.:]?\s*(.+?),?\s+-?\s*against\s*-?\s+(.+?)(?:;|,)?\s*(?:ET\.? AL\.?)?\s+(?:NOTICE OF SALE|Index)", flat, re.I)
        m = m or re.search(r"(?:COUNTY(?: OF [A-Za-z.]+)?|_{5,})\s*[,.:]?\s*([^_]{3,250}?)\s*,?\s*Plaintiffs?\b[^_]{0,60}?(?:against|vs?\.?)\s*-?\s*(.+?)\s*,?\s*Defendants?", flat)
        if m:
            out["plaintiff"], out["defendant"] = _clean(m.group(1)), _clean(m.group(2))
    if re.search(r"NOTICE OF SALE|SUPREME|FORECLOSURE NOTICE", out.get("plaintiff") or "", re.I):
        out["plaintiff"] = _clean(re.sub(r"^.*\b(?:SUPREME\s+COURT(?:\s+[A-Z]+)*?\s+COUNTY|COUNTY OF [A-Za-z.]+|NOTICE OF SALE)\b\s*", "", out["plaintiff"], flags=re.I))
    m = re.search(r"Index\s*(?:No\.?|Number|#)\s*:?\s*([A-Z]{0,3}\s?\d[\w/\-]*)", flat, re.I)
    if m:
        out["court_case"] = m.group(1).strip(" .")
    # The auction date: the latest "<Month d, yyyy> at <time>" in the notice (judgment dates come earlier and have no time).
    best = None
    flat = re.sub(r"\b(\d{1,2})(?:st|nd|rd|th)? day of (" + MONTHS + r"),?\s+(\d{4})", r"\2 \1, \3", flat, flags=re.I)
    flat = re.sub(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", lambda m: f"{datetime(int(m.group(3)), int(m.group(1)), int(m.group(2))):%B} {int(m.group(2))}, {m.group(3)}"
                  if 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31 else m.group(0), flat)
    for m in re.finditer(r"((?:" + MONTHS + r")\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})\s*,?\s*(?:at|@)\s*([\d:]+\s*(?:[ap]\.?\s?m\.?|o.?clock|noon))", flat, re.I):
        d = _date(m.group(1))
        if d and (best is None or d > best[0]):
            best = (d, m.group(2), m.start())
    if best is None:
        am = re.search(r"public auction|will sell", flat, re.I)
        if am:
            m = re.search(r"((?:" + MONTHS + r")\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})", flat[am.start():], re.I)
            if m:
                best = (_date(m.group(1)), None, am.start() + m.start())
    if best and best[0]:
        out["sale_date"] = best[0]
        if best[1]:
            out["sale_time"] = re.sub(r"\s+", "", best[1].replace(".", "")).upper()
        before = flat[max(0, best[2] - 300):best[2]]
        m = re.search(r"\bat\s+(?:the\s+)?([^.;]{8,200}?),?\s+on\s*(?:\w+day,?\s*)?$", before, re.I)
        if m:
            out["auction_place"] = _clean(m.group(1))
    aflat = re.sub(r"\s*\([^)]*\)", "", flat)
    for pat in (r"Street Address(?: of [^:]{0,40})?:\s*(\d[^;]+?)(?:\s{2}|;|\.\s|\s+Judgment|\s+Approx)",
                r"(?:Mortgaged Property|Property Address|Premises)\s*:\s*(\d[^;]+?)(?:,\s*County:|;|\.\s)",
                r"(?:commonly known as|(?:is|are) known as|known and designated as|known as|located at|a/k/a)\s+(\d[\w\s,./#&'-]+?)(?:\.\s|\.$|;|\s+(?:All|That|Said|Being|Section|SBL|Tax|Sec\.|Premises|Approximate|The|Sold|Subject|Dated)\b)"):
        m = re.search(pat, aflat, re.I)
        if m and re.search(r"[A-Za-z]{3,}", m.group(1)):
            out["address"] = _clean(re.sub(r"\([^)]*\)", "", m.group(1)))
            break
    if out.get("address") and "," not in out["address"]:
        m = re.search(r"(?:City|Town|Village)(?: and (?:Town|Village))? of\s+([A-Z][A-Za-z .]+?)\s*,", flat)
        if m:
            out["address"] += ", " + m.group(1).strip()
    m = re.search(r"Section\s*:?\s*([\w.]+)\s*,?\s*Block\s*:?\s*([\w.]+)\s*,?\s*(?:and\s+)?Lots?\s*:?\s*([\w.]+)", flat, re.I)
    if m:
        out["sbl"] = f"{m.group(1)}-{m.group(2)}-{m.group(3).strip('.')}"
    else:
        m = re.search(r"\b(?:SBL|Tax Map|S/B/L|Tax ID|Tax Parcel)\s*(?:No\.?|#|ID)?\s*:?\s*([\d][\d.\-/ ]{4,30})", flat, re.I)
        if m:
            out["sbl"] = _clean(m.group(1))
    m = re.search(r"approximate amount (?:of|due)[^$]{0,120}\$\s*([\d,]+(?:\.\d\d)?)", flat, re.I) or \
        re.search(r"(?:judgment|amount due|sum of)[^$]{0,80}\$\s*([\d,]+(?:\.\d\d)?)", flat, re.I)
    if m:
        out["judgment"] = money(m.group(1))
    m = re.search(r"([A-Z][A-Za-z.'\- ]{3,40}?),\s*Esq\.?,?\s*(?:as\s+)?Referee", flat) or \
        re.search(r"(?:^|[.;:]\s+|\s{2})([A-Z][A-Za-z.'\- ]{3,40}?),\s*(?:as\s+)?Referee\b", flat)
    if m and not re.search(r"undersigned|pursuant|index", m.group(1), re.I):
        out["referee"] = _clean(m.group(1))
    m = re.search(r"\n\s*([^\n]{5,160}?)\s*,?\s*Attorneys? for (?:the )?Plaintiff", t, re.I)
    if m:
        out["attorney"] = _clean(m.group(1))
    return out


def split_ny_address(a: str) -> tuple[str, str, str]:
    a = re.sub(r"\s*(?:a/k/a|aka|f/k/a)\s.*$", "", a, flags=re.I)
    z = re.search(r"\b(1[0-4]\d{3})\b", a)
    parts = [p.strip() for p in re.sub(r",?\s*(?:New York|NY|N\.Y\.)\s*(\d{5})?(-\d{4})?\s*$", "", a, flags=re.I).split(",") if p.strip()]
    street = parts[0] if parts else a
    city = parts[1] if len(parts) > 1 else ""
    return street, city, z.group(1) if z else ""


def classify(pc: str | None, defendant: str, text: str) -> tuple[str | None, str | None, str]:
    code = (pc or "").strip()[:3]
    t = (text or "").lower()
    if code:
        n = int(code) if code.isdigit() else 0
        if n == 411:
            return "target", f"{code}", f"NY property class {code} (apartments)"
        if 400 <= n < 500:
            return "target", f"{code}", f"NY property class {code} (commercial)"
        if 700 <= n < 800:
            return "target", f"{code}", f"NY property class {code} (industrial)"
        if 500 <= n < 600:
            return "target", f"{code}", f"NY property class {code} (recreation & entertainment)"
        if 300 <= n < 400:
            return None, None, f"Vacant land (class {code})"
        if n in (230,) and is_entity(defendant):
            return "possible", None, f"NY property class {code} (3-family); owner is a business entity"
        if 200 <= n < 300 and re.search(r"mixed[- ]use|commercial (?:unit|space|condo|building)|storefront", t):
            return "possible", None, f"NY property class {code} (residential), but the notice mentions commercial use"
        return None, None, f"Residential (class {code})"
    if re.search(r"\b(?:motel|hotel|restaurant|shopping (?:center|plaza)|warehouse|industrial|office building|commercial (?:property|building|premises)|apartment complex|marina)\b", t):
        return "possible", None, "Notice describes commercial property; no tax-parcel match"
    if is_entity(defendant) and not re.search(r"\b(?:condominium unit|residence|dwelling|single family)\b", t):
        return "possible", None, "No tax-parcel match; owner is a business entity"
    return None, None, "Residential"


# Counties missing from the state's public parcel layer, read from their own (or another state agency's) layer.
# Field names are mapped to the state layer's so the rest of the code doesn't change.
SARATOGA = "https://services8.arcgis.com/L31p4Kvi5t2HjDqc/arcgis/rest/services/2025_Parcels/FeatureServer/74/query"
MOHAWK = "https://services2.arcgis.com/okXm0pb6aWH6XOGI/arcgis/rest/services/Mohawk_Property_Class_by_Parcel/FeatureServer/0/query"
MONROE = "https://services1.arcgis.com/yisUfwZZ4fyubK3R/arcgis/rest/services/Monroe_County_Parcels/FeatureServer/0/query"
MOHAWK_COUNTIES = {"Schenectady", "Delaware", "Fulton", "Herkimer", "Madison", "Schoharie", "Saratoga"}


def _saratoga_attrs(a: dict) -> dict:
    num, _, street = (a.get("PROP_ADDR") or "").partition(" ")
    return {"COUNTY_NAME": "Saratoga", "MUNI_NAME": a.get("MUNI"), "PARCEL_ADDR": a.get("PROP_ADDR"), "PRINT_KEY": a.get("PRINT_KEY"),
            "SBL": a.get("SBL"), "LOC_ST_NBR": num, "LOC_STREET": street, "PROP_CLASS": a.get("PRP_CLS_CODE"),
            "USED_AS_DESC": a.get("PROP_CLASS"), "LAND_AV": a.get("LAND_AV"), "TOTAL_AV": a.get("TOTAL_AV"), "ACRES": a.get("ACRES"),
            "PRIMARY_OWNER": a.get("OWNER"), "MAIL_ADDR": a.get("MAIL_1ADDR"), "MAIL_CITY": a.get("MAIL_CITY"),
            "MAIL_STATE": a.get("MAIL_STATE"), "MAIL_ZIP": a.get("MAIL_ZIP")}


def _monroe_attrs(a: dict) -> dict:
    return {"COUNTY_NAME": "Monroe", "MUNI_NAME": a.get("PARCELADDRESSCITY"), "PARCEL_ADDR": a.get("PARCELADDRESS"),
            "PRINT_KEY": a.get("PRINTKEY"), "SBL": a.get("COUNTYSBL"), "LOC_ST_NBR": a.get("PARCELADDRESSNUMBER"),
            "LOC_STREET": a.get("PARCELADDRESSSTREETNAME"), "PROP_CLASS": a.get("PROPERTYCLASS"),
            "USED_AS_DESC": a.get("PROPERTYCLASSDESCRIPTION"), "TOTAL_AV": a.get("TOTALASSESSEDVALUE"),
            "LAND_AV": a.get("LANDASSESSEDVALUE"), "ACRES": a.get("ACRES"), "YR_BLT": a.get("YEARBUILT") or None,
            "PRIMARY_OWNER": a.get("OWNERNAME1"), "ADD_OWNER": a.get("OWNERNAME2")}


def _mohawk_attrs(a: dict) -> dict:
    return {"COUNTY_NAME": a.get("County"), "PRINT_KEY": a.get("PrintKey"), "SBL": a.get("SBL"),
            "PROP_CLASS": a.get("PROP_CLASS"), "USED_AS_DESC": a.get("PropClass_Desc") or a.get("PROP_DESC"),
            "YR_BLT": a.get("YR_BUILT") or None}


class NYParcels:
    def __init__(self, http: Http):
        self.http = http

    def at_point(self, county: str, lat: float, lon: float) -> tuple[dict | None, dict | None]:
        """The parcel under a geocoded point, for counties whose layer has no street address (Mohawk layer)."""
        url, conv = (SARATOGA, _saratoga_attrs) if county == "Saratoga" else (MOHAWK, _mohawk_attrs) if county in MOHAWK_COUNTIES \
            else (PARCELS, lambda a: a)
        # Geocoded points often land on the street, so look a few metres around and take the closest lot.
        d2 = 0.00025
        try:
            d = self.http.json(url, params={"geometry": f"{lon - d2},{lat - d2},{lon + d2},{lat + d2}", "geometryType": "esriGeometryEnvelope",
                                            "inSR": "4326", "spatialRel": "esriSpatialRelIntersects", "outFields": "*",
                                            "returnGeometry": "true", "outSR": "4326", "f": "geojson", "resultRecordCount": "40"})
        except Exception as e:  # noqa: BLE001
            log.warning("NY parcel point lookup failed (%s): %s", county, e)
            return None, None
        feats = [f for f in d.get("features") or [] if centroid(f.get("geometry"))]
        if not feats:
            return None, None
        best = min(feats, key=lambda f: (centroid(f["geometry"])[0] - lat) ** 2 + (centroid(f["geometry"])[1] - lon) ** 2)
        return conv(best["properties"]), best.get("geometry")

    def lookup(self, county: str, street: str, city: str) -> tuple[dict | None, dict | None]:
        if county == "Saratoga":
            return self._saratoga(street, city)
        if county == "Monroe":
            return self._monroe(street, city)
        if county in MOHAWK_COUNTIES:
            from .common import geocode
            pt = geocode(self.http, street, city, "NY")
            return self.at_point(county, *pt) if pt else (None, None)
        s = norm_street(street)
        m = re.match(r"(\d+)[A-Z]?(?:\s*-\s*\d+)?\s+(.*)", s)
        if not m or not county:
            return None, None
        num, name = m.group(1), m.group(2)
        words = [w for w in name.split() if w not in ("N", "S", "E", "W", "ST", "AVE", "RD", "DR", "LN", "BLVD", "PL", "CT", "HWY", "RTE")]
        key = max(words, key=len) if words else name.split()[0]
        safe = lambda x: x.replace("'", "''")
        cname = re.sub(r"[^A-Za-z]", "", county) if county.lower().startswith(("st", "new york")) else county   # 'StLawrence'
        where = f"COUNTY_NAME='{safe(cname)}' AND LOC_ST_NBR='{num}' AND LOC_STREET LIKE '%{safe(key)}%'"
        try:
            feats = arcgis_query(self.http, PARCELS, where, PARCEL_FIELDS, geometry=True, n=25)
        except Exception as e:  # noqa: BLE001
            log.warning("NY parcel lookup failed (%s): %s", where, e)
            return None, None
        if not feats:
            return None, None
        cityu = (city or "").upper()

        def score(f):
            a = f["properties"]
            return (cityu and cityu in f"{a.get('MUNI_NAME') or ''} {a.get('CITYTOWN_NAME') or ''}".upper(),
                    norm_street(f"{a.get('LOC_ST_NBR')} {a.get('LOC_STREET')}") == s, a.get("FULL_MARKET_VAL") or 0)
        best = max(feats, key=score)
        return best["properties"], best.get("geometry")

    def _monroe(self, street: str, city: str) -> tuple[dict | None, dict | None]:
        m = re.match(r"(\d+)[A-Z]?\s+(.*)", norm_street(street))
        if not m:
            return None, None
        words = [w for w in m.group(2).split() if w not in ("N", "S", "E", "W", "ST", "AVE", "RD", "DR", "LN", "BLVD", "PL", "CT", "HWY", "RTE")]
        key = (max(words, key=len) if words else m.group(2).split()[0]).replace("'", "''")
        try:
            feats = arcgis_query(self.http, MONROE, f"PARCELADDRESSNUMBER='{m.group(1)}' AND UPPER(PARCELADDRESSSTREETNAME) LIKE '%{key}%'",
                                 "*", geometry=True, n=25)
        except Exception as e:  # noqa: BLE001
            log.warning("Monroe parcel lookup failed (%s): %s", street, e)
            return None, None
        s = norm_street(street)
        feats = [f for f in feats if norm_street(f["properties"].get("PARCELADDRESS")) == s]   # same street, not a lookalike
        if not feats:
            return None, None
        cityu = (city or "").upper()
        best = max(feats, key=lambda f: (bool(cityu) and cityu in (f["properties"].get("PARCELADDRESSCITY") or "").upper(),
                                         f["properties"].get("TOTALASSESSEDVALUE") or 0))
        return _monroe_attrs(best["properties"]), best.get("geometry")

    def _saratoga(self, street: str, city: str) -> tuple[dict | None, dict | None]:
        s = norm_street(street)
        m = re.match(r"(\d+)[A-Z]?\s+(.*)", s)
        if not m:
            return None, None
        words = [w for w in m.group(2).split() if w not in ("N", "S", "E", "W", "ST", "AVE", "RD", "DR", "LN", "BLVD", "PL", "CT", "HWY", "RTE")]
        key = (max(words, key=len) if words else m.group(2).split()[0]).replace("'", "''")
        try:
            feats = arcgis_query(self.http, SARATOGA, f"PROP_ADDR LIKE '{m.group(1)} %{key}%'", "*", geometry=True, n=25)
        except Exception as e:  # noqa: BLE001
            log.warning("Saratoga parcel lookup failed (%s): %s", street, e)
            return None, None
        if not feats:
            return None, None
        cityu = (city or "").upper()
        best = max(feats, key=lambda f: (bool(cityu) and cityu in (f["properties"].get("MUNI") or "").upper(),
                                         norm_street(f["properties"].get("PROP_ADDR")) == s, f["properties"].get("TOTAL_AV") or 0))
        return _saratoga_attrs(best["properties"]), best.get("geometry")


def _parcel_props(a: dict) -> dict:
    owner = " / ".join(x for x in [a.get("PRIMARY_OWNER"), a.get("ADD_OWNER")] if x)
    mail = ", ".join(x for x in [a.get("MAIL_ADDR") or a.get("PO_BOX"), a.get("MAIL_CITY"), a.get("MAIL_STATE"), a.get("MAIL_ZIP")] if x)
    return {
        "owner": owner, "owner_mailing": mail, "net_value": a.get("FULL_MARKET_VAL") or a.get("TOTAL_AV"),
        "value_label": "Full market value (NYS)" if a.get("FULL_MARKET_VAL") else None,
        "land_val": a.get("LAND_AV"), "imprvt_val": (a.get("TOTAL_AV") or 0) - (a.get("LAND_AV") or 0) or None,
        "calc_acre": a.get("ACRES") or a.get("CALC_ACRES"), "yr_constr": a.get("YR_BLT") or None,
        "bldg_desc": " · ".join(x for x in [a.get("USED_AS_DESC"), a.get("BLDG_STYLE_DESC"),
                                            f"{int(a['GFA']):,} SF" if a.get("GFA") else (f"{int(a['SQ_FT']):,} SF" if a.get("SQ_FT") else "")] if x),
        "parcel_id": a.get("PRINT_KEY") or a.get("SBL"), "muni": (a.get("MUNI_NAME") or "").title() or None,
        "use_code": a.get("PROP_CLASS"),
    }


def run(http: Http | None = None, days: int = 75) -> dict:
    http = http or Http(delay=0.25)
    errors: dict[str, str] = {}
    notices = fetch_notices(http, days=days)
    log.info("NY: %d foreclosure-sale notices in the last %d days", len(notices), days)
    # A notice runs four weeks; keep the latest printing per case and premises.
    by_case: dict[str, dict] = {}
    for n in notices:
        p = parse_notice(n.get("text", ""))
        county = (p.get("county") or (n.get("county") or "").split(",")[0].replace("County", "")).strip().title()
        if county.upper() in NYC or "amsterdam news" in (n.get("newspapername") or "").lower():
            continue
        if not p.get("address") or not p.get("sale_date"):
            continue
        p.update({"county": county, "notice_id": n.get("id"), "newspaper": n.get("newspapername"),
                  "published": datetime.utcfromtimestamp((n.get("publishedtimestamp") or 0) / 1000).date().isoformat(),
                  "text": n.get("text", "")})
        k = f"{county}|{p.get('court_case') or ''}|{norm_street(split_ny_address(p['address'])[0])}"
        if k not in by_case or p["published"] > by_case[k]["published"]:
            by_case[k] = p
    cutoff = (date.today()).isoformat()
    parcels = NYParcels(http)
    props = []
    for k, p in by_case.items():
        if p["sale_date"] < cutoff:
            continue
        street, city, zip_ = split_ny_address(p["address"])
        attrs, geom = parcels.lookup(p["county"], street, city)
        cat, cls, reason = classify(attrs.get("PROP_CLASS") if attrs else None, p.get("defendant", ""), p["text"])
        if cat is None:
            continue
        snippet = re.sub(r"\s+", " ", p["text"]).strip()
        out = {
            "property_id": f"ny:{p['county']}:{p.get('court_case') or ''}:{norm_street(street)}",
            "state": "NY", "category": cat, "category_reason": reason, "prop_class": cls,
            "class_label": ((attrs or {}).get("USED_AS_DESC") or (attrs or {}).get("BLDG_STYLE_DESC") or None) if cls else None,
            "class_system": "NYS Real Property System property class" if cls else None, "county": p["county"],
            "street": street, "city": city, "zip": zip_, "muni": city.title() if city else p["county"],
            "sale_date": p["sale_date"], "sale_time": p.get("sale_time"), "auction_place": p.get("auction_place"),
            "latest_status": "Scheduled", "status_history": [["Notice of sale published", p["published"]], ["Scheduled", p["sale_date"]]],
            "court_case": p.get("court_case"), "plaintiff": p.get("plaintiff"), "defendant": p.get("defendant"),
            "judgment": p.get("judgment"), "attorney": p.get("referee"), "attorney_role": "Referee (court-appointed seller)",
            "attorney_firm": p.get("attorney"), "stated_sbl": p.get("sbl"),
            "description": snippet[:2500], "newspaper": p.get("newspaper"),
            "detail_url": NOTICE_PAGE + (p.get("notice_id") or ""),
            "source": f"Notice of sale, {p.get('newspaper')} ({p['published']})",
            "sheriff_number": p.get("notice_id"),
        }
        if attrs:
            out.update({k2: v for k2, v in _parcel_props(attrs).items() if v not in (None, "", 0)})
        c = centroid(geom)
        if c:
            out["lat"], out["lon"], out["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
        g = slim_geometry(geom)
        if g:
            out["parcel_geom"] = g
        props.append(out)
    return {"properties": props, "seen": len(by_case), "errors": errors}

"""Maryland foreclosure auctions, classified in Maryland's own terms.

Maryland forecloses mostly by power of sale: the court-appointed substitute trustees hire an
auctioneer, advertise in a local newspaper, and sell at the courthouse door. The Judiciary Case
Search has a captcha, so the readable public sources are the auctioneers' own sale calendars:

  Tidewater Auctions   weekly calendar for every Maryland county (and DC), cancellations marked.
  Alex Cooper          foreclosure auction list (Auction Mobility JSON feed behind the site).

Maryland has one statewide assessment system (SDAT). Every listing is matched to its SDAT account
on the MD iMap parcel layer, and classified by SDAT's land use code (C Commercial, CC Commercial
Condominium, CR Commercial/Residential, RC Residential/Commercial, I Industrial, M Apartments) plus
SDAT's commercial/industrial use code (e.g. "30000 STORE Store: Retail", "50000 WAREHOUSE Warehouse").
"""
from __future__ import annotations

import datetime as dt
import html as htmlmod
import logging
import re

from bs4 import BeautifulSoup

from .common import Http, arcgis_query, centroid, slim_geometry

log = logging.getLogger(__name__)

TIDEWATER = "https://www.tidewaterauctions.com/upcoming-real-estate-auctions/"
ALEX_COOPER = "https://realestate.alexcooper.com/ajax/lots/"
SDAT = "https://mdgeodata.md.gov/imap/rest/services/PlanningCadastre/MD_ParcelBoundaries/MapServer/0/query"
SDAT_FIELDS = ("JURSCODE,ACCTID,ADDRESS,STRTNUM,STRTDIR,STRTNAM,STRTTYP,STRTUNT,CITY,ZIPCODE,LU,DESCLU,CIUSE,DESCCIUSE,"
               "ZONING,ACRES,LANDAREA,LUOM,YEARBLT,SQFTSTRC,BLDG_STORY,BLDG_UNITS,DESCBLDG,DESCSTYL,NFMLNDVL,NFMIMPVL,"
               "NFMTTLVL,TRADATE,CONSIDR1,OOI,OWNADD1,OWNCITY,OWNSTATE,OWNERZIP,SDATWEBADR")

JURS = {"allegany": "ALLE", "anne arundel": "ANNE", "baltimore city": "BACI", "baltimore county": "BACO", "calvert": "CALV",
        "caroline": "CARO", "carroll": "CARR", "cecil": "CECI", "charles": "CHAR", "dorchester": "DORC", "frederick": "FRED",
        "garrett": "GARR", "harford": "HARF", "howard": "HOWA", "kent": "KENT", "montgomery": "MONT", "prince georges": "PRIN",
        "queen annes": "QUEE", "somerset": "SOME", "st marys": "STMA", "talbot": "TALB", "washington": "WASH",
        "wicomico": "WICO", "worcester": "WORC"}
COUNTY_NAME = {v: (k.title().replace("Georges", "George's").replace("Annes", "Anne's").replace("St Marys", "St. Mary's")
                   .replace(" County", "")) for k, v in JURS.items()}
COUNTY_NAME["BACO"] = "Baltimore County"
COUNTY_NAME["BACI"] = "Baltimore City"

# SDAT land use codes we track -> map group
LU_GROUP = {"C": "Commercial", "CC": "Commercial", "CR": "Commercial", "RC": "Commercial", "I": "Industrial", "M": "Apartments"}


def jurs_code(county: str | None) -> str | None:
    c = re.sub(r"[^a-z ]", "", (county or "").lower()).replace(" county", "").strip()
    if c == "baltimore":
        return "BACO" if "county" in (county or "").lower() else "BACI"
    return JURS.get(c)


def md_group(lu: str | None, ciuse: str | None) -> str | None:
    lu = (lu or "").strip().upper()
    ci = (ciuse or "").strip()
    if ci.startswith("01"):                                  # HOUSING Apartments ...
        return "Apartments"
    grp = LU_GROUP.get(lu)
    if not grp:
        return None
    if ci in ("00010", "00070", "12010"):                     # residence on commercial land, co-op unit, parking space
        return None
    if grp == "Commercial" and re.match(r"5[0-8]", ci):      # WAREHOUSE / INDUSTRY use codes
        return "Industrial"
    return grp


_DIRS = {"NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "N": "N", "S": "S", "E": "E", "W": "W"}
_TYPES = r"STREET|ST|AVENUE|AVE|ROAD|RD|DRIVE|DR|LANE|LN|COURT|CT|PLACE|PL|WAY|BOULEVARD|BLVD|TERRACE|TER|CIRCLE|CIR|PIKE|" \
         r"HIGHWAY|HWY|PARKWAY|PKWY|TRAIL|TRL|SQUARE|SQ|ALLEY|XING|CROSSING|RUN|LOOP|ROW|WALK|PATH"


def parse_address(text: str) -> dict | None:
    """'HUD SALE: 114 Jackpine Drive, Pasadena, MD 21122 - ALL DEPOSITS ...' -> parts. None when not in MD."""
    t = re.sub(r"\s+", " ", htmlmod.unescape(text or "")).strip()
    t = re.sub(r"^HUD SALE:\s*", "", t, flags=re.I)
    t = re.split(r"\s+-\s+ALL DEPOSITS", t, flags=re.I)[0].strip()
    m = re.match(r"^(?P<street>.+?),\s*(?:(?P<unit>(?:Unit|Apt|Suite|#)[^,]*),\s*)?(?:[^,]*?(?:Space|Garage)[^,]*,\s*)*"
                 r"(?P<city>[^,]+?),\s*(?:(?P<state>[A-Z]{2})\s+)?(?P<zip>\d{5})\b", t)
    if not m:
        return None
    if m.group("state") and m.group("state") != "MD":
        return None
    street = re.sub(r"\s+(?:a/?k/?a|and|&)\s+.*$", "", m.group("street"), flags=re.I).strip()
    nm = re.match(r"^(\d+)(?:-\d+)?(?:\s+1/2)?\s+(.+)$", street)
    num, name = (int(nm.group(1)), nm.group(2)) if nm else (None, street)
    words = name.upper().replace(".", "").split()
    if words and words[0] in _DIRS and len(words) > 1:
        words = words[1:]
    if words and words[-1] in _DIRS and len(words) > 1:
        words = words[:-1]
    core = [w for w in words if not re.fullmatch(_TYPES, w)] or words
    return {"street": street, "unit": m.group("unit"), "city": m.group("city").strip(), "zip": m.group("zip"),
            "num": num, "name_key": core[0] if core else "", "name_words": core, "raw": t}


def parse_tidewater(page: str) -> list[dict]:
    soup = BeautifulSoup(page, "lxml")
    out = []
    for blk in soup.select("div.us-block"):
        date = blk.select_one("[id*='_lblDate_']")
        county = blk.select_one("[id*='_lblName_']")
        if not date or not county:
            continue
        try:
            d = dt.datetime.strptime(date.get_text(strip=True), "%m/%d/%y").date().isoformat()
        except ValueError:
            continue
        for it in blk.select("div.us-sale-item"):
            if "us-sale-header" in (it.get("class") or []):
                continue
            addr = it.select_one("div.us-sale-address")
            if not addr:
                continue
            cancelled = it.select_one("input[id*='hdnCancelled']")
            time_ = it.select_one("div.us-sale-time")
            dep = it.select_one("div.us-sale-deposit")
            client = it.select_one("div.us-sale-client")
            ad = it.select_one("div.us-sale-ad a[href]")
            out.append({"sale_date": d, "county": county.get_text(strip=True), "time": time_.get_text(strip=True) if time_ else "",
                        "address": addr.get_text(" ", strip=True), "deposit": dep.get_text(strip=True) if dep else "",
                        "client": client.get_text(strip=True) if client else "",
                        "cancelled": bool(cancelled and cancelled.get("value") == "1"),
                        "ad_url": ("https://www.tidewaterauctions.com" + ad["href"] if ad["href"].startswith("/") else ad["href"]) if ad and not ad["href"].startswith("javascript") else None})
    return out


def fetch_tidewater(http: Http) -> list[dict]:
    r = http.get(TIDEWATER)
    rows = parse_tidewater(r.text)
    soup = BeautifulSoup(r.text, "lxml")
    weeks = [o.get("value") for o in soup.select("select[name$='ddlWeeks'] option")]
    form = {i.get("name"): i.get("value", "") for i in soup.select("input[type=hidden][name^='__']")}
    for w in weeks[1:]:
        data = dict(form)
        data.update({"__EVENTTARGET": "ctl00$ContentPlaceHolder1$ddlWeeks", "__EVENTARGUMENT": "",
                     "ctl00$ContentPlaceHolder1$ddlWeeks": w, "ctl00$ContentPlaceHolder1$ddlCounties": "all"})
        try:
            r2 = http.s.post(TIDEWATER, data=data, timeout=http.timeout)
            r2.raise_for_status()
            rows += parse_tidewater(r2.text)
        except Exception as e:  # noqa: BLE001
            log.warning("Tidewater week %s: %s", w, e)
    return rows


def fetch_alex_cooper(http: Http, max_pages: int = 8) -> list[dict]:
    today = dt.date.today().isoformat()
    out = []
    for page in range(1, max_pages + 1):
        d = http.json(ALEX_COOPER, params={"lot_type": "foreclosure", "status": "active", "order_by": "auction_date",
                                           "order": "desc", "limit": 100, "page": page},
                      headers={"X-Requested-With": "XMLHttpRequest", "Accept": "application/json"})
        lots = d.get("result_page") or []
        older = False
        for l in lots:
            a = l.get("auction") or {}
            ts = a.get("time_start") or ""
            if ts[:10] and ts[:10] < today:
                older = True
                continue
            title = l.get("title") or a.get("title") or ""
            m = re.match(r"^\s*(\d{1,2}:\d{2}\s*[ap]m)\s+(.*?)(?:\s+Dep\.\s*(\$[\d,]+).*)?$", title, re.I)
            out.append({"sale_date": _local_date(ts), "county": a.get("county") or "", "time": m.group(1) if m else "",
                        "address": m.group(2) if m else title, "deposit": m.group(3) if m and m.group(3) else "",
                        "lot_id": l.get("row_id"), "location": a.get("location_description") or "",
                        "url": ("https://realestate.alexcooper.com" + a["_detail_url"]) if a.get("_detail_url") else None})
        if older or len(lots) < 100:
            break
    return out


def _local_date(ts: str) -> str | None:
    try:
        t = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return (t - dt.timedelta(hours=5)).date().isoformat()   # Eastern (sale times are daytime, DST doesn't flip the day)
    except ValueError:
        return None


class SDATLookup:
    def __init__(self, http: Http):
        self.http = http

    def find(self, jurs: str, a: dict) -> tuple[dict | None, dict | None]:
        if not a.get("num") or not a.get("name_key"):
            return None, None
        key = re.sub(r"[^A-Z0-9 ]", "", a["name_key"])
        where = f"JURSCODE='{jurs}' AND STRTNUM={a['num']} AND STRTNAM LIKE '{key}%'"
        feats = arcgis_query(self.http, SDAT, where, SDAT_FIELDS, geometry=True, n=20)
        if not feats:
            return None, None
        words = set(a["name_words"])
        unit = re.sub(r"\D", "", a.get("unit") or "")

        def score(f):
            p = f["properties"]
            s = len(words & set((p.get("STRTNAM") or "").upper().split()))
            if unit and re.sub(r"\D", "", p.get("STRTUNT") or "") == unit:
                s += 2
            if (p.get("ZIPCODE") or "")[:5] == a.get("zip"):
                s += 1
            return s
        best = max(feats, key=score)
        return best["properties"], best.get("geometry")


def sdat_fields(s: dict) -> dict:
    lu = (s.get("LU") or "").strip()
    ci = (s.get("CIUSE") or "").strip()
    grp = md_group(lu, ci)
    ci_desc = re.sub(r"^[A-Z]+\s+", "", s.get("DESCCIUSE") or "").strip()
    trad = str(s.get("TRADATE") or "")
    return {
        "pa_group": grp or "", "prop_class": (s.get("DESCLU") or lu or "").strip() or None,
        "class_label": f"{ci} {ci_desc}".strip() if ci else f"Land use {lu}",
        "class_system": "Maryland SDAT land use + commercial/industrial use code (statewide)",
        "net_value": s.get("NFMTTLVL") or None, "value_label": "SDAT full cash value",
        "land_val": s.get("NFMLNDVL") or None, "imprvt_val": s.get("NFMIMPVL") or None,
        "yr_constr": s.get("YEARBLT") if isinstance(s.get("YEARBLT"), int) and s["YEARBLT"] > 1700 else None,
        "bldg_desc": " · ".join(x for x in [ci_desc or (s.get("DESCBLDG") or "").title(),
                                            f"{int(s['SQFTSTRC']):,} SF" if s.get("SQFTSTRC") else "",
                                            f"{int(s['BLDG_UNITS'])} units" if s.get("BLDG_UNITS") and s["BLDG_UNITS"] > 1 else "",
                                            f"{s['BLDG_STORY']} stories" if s.get("BLDG_STORY") else ""] if x),
        "land_desc": f"Zoning {s['ZONING'].strip()}" if (s.get("ZONING") or "").strip() else None,
        "calc_acre": round(float(s["ACRES"]), 3) if s.get("ACRES") else None,
        "last_sale_price": s.get("CONSIDR1") or None,
        "last_sale_date": f"{trad[:4]}-{trad[4:6]}-{trad[6:8]}" if re.fullmatch(r"\d{8}", trad) else None,
        "owner_mailing": ", ".join(str(x).strip() for x in [s.get("OWNADD1"), s.get("OWNCITY"), s.get("OWNSTATE"), s.get("OWNERZIP")]
                                   if x and str(x).strip()),
        "parcel_id": s.get("ACCTID"), "parcel_url": s.get("SDATWEBADR"),
        "owner_occupied": (s.get("OOI") or "").strip() == "H",
    }


def run(include_tidewater: bool = True, include_alex_cooper: bool = True) -> dict:
    http = Http(delay=0.2)
    sd = SDATLookup(http)
    errors: dict[str, str] = {}
    listings: list[tuple[str, dict]] = []
    for name, fn, on in (("Tidewater Auctions", fetch_tidewater, include_tidewater),
                         ("Alex Cooper", fetch_alex_cooper, include_alex_cooper)):
        if not on:
            continue
        for attempt in (1, 2):
            try:
                rows = fn(http)
                listings += [(name, r) for r in rows]
                log.info("MD %s: %d listings", name, len(rows))
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 2:
                    errors[name] = str(e)[:200]
    seen = 0
    props: dict[str, dict] = {}
    for src, r in listings:
        if r.get("cancelled"):
            continue
        jurs = jurs_code(r.get("county"))
        if not jurs:
            continue                                         # DC and other states
        a = parse_address(r["address"])
        if not a:
            continue
        seen += 1
        try:
            s, geom = sd.find(jurs, a)
        except Exception as e:  # noqa: BLE001
            errors[f"SDAT {r['address'][:60]}"] = str(e)[:200]
            continue
        if not s:
            continue
        f = sdat_fields(s)
        if not f["pa_group"]:
            continue
        pid = f"md:{s['ACCTID']}"
        dep = r.get("deposit") or ""
        p = props.get(pid) or {
            "property_id": pid, "state": "MD", "category": "target",
            "category_reason": f"SDAT land use {s.get('LU')} ({(s.get('DESCLU') or '').strip()})",
            **f, "county": COUNTY_NAME.get(jurs, r.get("county")), "muni": a["city"].title(),
            "street": a["street"] + (f", {a['unit']}" if a.get("unit") else ""), "city": a["city"].upper(), "zip": a["zip"],
            "sale_kind": "Trustee foreclosure auction", "sources_seen": [], "sheriff_number": s.get("ACCTID"),
        }
        if not p.get("sale_date") or (r.get("sale_date") and r["sale_date"] > p["sale_date"]):
            p["sale_date"] = r.get("sale_date")
        dep_v = float(re.sub(r"[^\d.]", "", dep)) if re.search(r"\d", dep) else None
        if dep_v:
            p["deposit"] = dep_v
        p["latest_status"] = "Scheduled"
        p["status_history"] = [["Scheduled", p["sale_date"]]]
        p["description"] = " · ".join(x for x in [f"Sale {r.get('time')}" if r.get("time") else "", r.get("location") or "",
                                                  f"Trustee client {r['client']}" if r.get("client") else ""] if x)
        if src not in p["sources_seen"]:
            p["sources_seen"].append(src)
        p["source"] = " + ".join(p["sources_seen"])
        url = r.get("url") or r.get("ad_url")
        if url and not p.get("detail_url"):
            p["detail_url"] = url
        p.setdefault("list_url", TIDEWATER if src.startswith("Tidewater") else "https://realestate.alexcooper.com/foreclosures")
        if geom:
            c = centroid(geom)
            if c:
                p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
            g = slim_geometry(geom)
            if g:
                p["parcel_geom"] = g
        props[pid] = p
    for p in props.values():
        p.pop("sources_seen", None)
    return {"properties": list(props.values()), "seen": seen, "errors": errors}

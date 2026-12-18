"""Pennsylvania sheriff sales.

Philadelphia, Montgomery and Lehigh sheriffs publish on CivilView (the same system most NJ
sheriffs use). Philadelphia lists the OPA account number, so property class, owner, market
value and lot outline come straight from the city's OPA data (phl.carto.com). Montgomery
and Lehigh list a tax parcel number; their parcel layers give the outline, and the sheriff's
own description ("C-Commercial", "R-single Family") gives the use.
"""
from __future__ import annotations

import json
import logging
import re

from bs4 import BeautifulSoup

from ..civilview import CivilViewClient, clean, parse_date, parse_detail, property_id_from_href
from .common import Http, arcgis_query, centroid, first_party_entity, is_entity, money, norm_street, slim_geometry

log = logging.getLogger(__name__)

COUNTIES = {60: "Philadelphia", 23: "Montgomery", 51: "Lehigh"}
OPA_SQL = "https://phl.carto.com/api/v2/sql"
MONT_PARCELS = "https://gis.montcopa.org/arcgis/rest/services/Parcels/Montgomery_County_Parcels/MapServer/10/query"
LEHIGH_PARCELS = "https://services.pasda.psu.edu/server/rest/services/pasda/LehighCounty/MapServer/5/query"
OPA_PAGE = "https://property.phila.gov/?p="

# Pennsylvania has no statewide class like NJ's 4A/4B/4C: each county classifies in its own terms.
# We keep the county's own class and use description, and file each property under one of PA's
# broad assessment groups (the State Tax Equalization Board reports Commercial and Industrial;
# 5+ unit apartments sit under Commercial in most counties, so they get their own filter).
# Philadelphia OPA category codes we track -> group:
OPA_GROUP = {"3": "Commercial", "4": "Commercial", "7": "Commercial", "9": "Commercial", "10": "Commercial",
             "11": "Commercial", "15": "Commercial", "5": "Industrial", "14": "Apartments"}
GROUP_LETTER = {"C": "Commercial", "I": "Industrial"}


def pa_class_fields(group: str | None, native: str | None, use: str | None, system: str) -> dict:
    tidy = lambda x: " ".join(w[:1].upper() + w[1:].lower() for w in re.sub(r"\s+", " ", x).strip(" -").split()) if x else None
    return {"pa_group": group or "", "prop_class": tidy(native), "class_label": tidy(use), "class_system": system}


def parse_list_all(html: str, county_id: int) -> list[dict]:
    """Every column of the CivilView list, keyed by header text."""
    soup = BeautifulSoup(html, "lxml")
    table = None
    for t in soup.find_all("table"):
        first = t.find("tr")
        if first and "sheriff #" in clean(first.get_text(" ")).lower() or (first and "opa #" in clean(first.get_text(" ")).lower()):
            table = t
    if table is None:
        return []
    trs = table.find_all("tr")
    heads = [clean(c.get_text(" ")).lower().rstrip(":") for c in trs[0].find_all(["th", "td"])]
    out = []
    for tr in trs[1:]:
        link = tr.find("a", href=True)
        pid = property_id_from_href(link["href"]) if link else None
        if not pid:
            continue
        row = {"cv_id": pid, "county_id": county_id}
        for h, c in zip(heads, tr.find_all(["td", "th"])):
            if h:
                row[h] = clean(c.get_text(" "))
        out.append(row)
    return out


_SUFFIXES = {"STREET", "ST", "AVENUE", "AVE", "ROAD", "RD", "DRIVE", "DR", "LANE", "LN", "PIKE", "BOULEVARD", "BLVD",
             "PLACE", "PL", "WAY", "COURT", "CT", "TERRACE", "TER", "CIRCLE", "CIR", "HIGHWAY", "HWY", "PARKWAY", "PKWY",
             "ALLEY", "SQUARE", "TURNPIKE", "TPKE", "BROADWAY", "WALK", "ROW", "MALL", "PLAZA", "EXPRESSWAY", "TRAIL"}


def split_pa_address(addr: str) -> tuple[str, str, str]:
    """'2321 NORTH BROAD STREET PHILADELPHIA PA 19132' -> ('2321 North Broad Street', 'PHILADELPHIA', '19132')."""
    a = clean(addr)
    m = re.match(r"^(.*?)[,\s]+PA\.?\s*(\d{5})?(?:-\d{4})?\s*$", a, re.I)
    if not m:
        return a, "", ""
    words = m.group(1).replace(",", " ").split()
    zip_ = m.group(2) or ""
    # The street ends at the last street-type word (or route number); the rest is the city.
    cut = None
    for i, w in enumerate(words[:-1]):
        u = w.upper().rstrip(".")
        if u in _SUFFIXES or (i > 0 and words[i - 1].upper() in ("ROUTE", "RTE", "RT") and u.isdigit()):
            cut = i
    if cut is None:
        cut = len(words) - 2
    street, city = " ".join(words[:cut + 1]), " ".join(words[cut + 1:])
    street = re.sub(r"\s+A/?K/?A\b.*$", "", street, flags=re.I).strip()
    if street.isupper():
        street = street.title()
    return street, city.upper(), zip_


def classify_desc(desc: str, defendant: str) -> tuple[str | None, dict, str]:
    """Montgomery/Lehigh sheriff descriptions, e.g. 'C - RETAIL AND SHOP', 'R-Single Family'.
    -> (category, class fields, reason). category None = not tracked."""
    raw = (desc or "").strip()
    d = raw.lower()
    m = re.match(r"^([A-Za-z])\s*-\s*(.*)$", raw)
    letter, use = (m.group(1).upper(), m.group(2)) if m else ("", raw)
    sysname = "County land use (sheriff listing)"
    if re.search(r"vacant|land only|\blot\b|open space|common area", d) and not re.search(r"comm|ind|apart", d):
        return None, {}, "Vacant land"
    if re.search(r"apart|multi.?fam.*(?:[5-9]|\d{2})|(?:[5-9]|\d{2})\s*units?", d):
        return "target", pa_class_fields("Apartments", GROUP_LETTER.get(letter, "Commercial"), use, sysname), f"Sheriff's description: {raw}"
    if letter == "I" or re.search(r"indust|warehouse|manuf", d):
        return "target", pa_class_fields("Industrial", "Industrial", use, sysname), f"Sheriff's description: {raw}"
    if letter == "C" or re.search(r"commer|retail|office|store|mixed|restaur|hotel|motel|garage|gas station|business", d):
        return "target", pa_class_fields("Commercial", "Commercial", use, sysname), f"Sheriff's description: {raw}"
    if letter == "R" or re.search(r"resid|single|famil|dwelling|condo|town ?house|twin|row", d):
        return None, {}, f"Residential ({raw})"
    if first_party_entity(defendant):
        return "possible", pa_class_fields("", None, None, sysname), "No use given; owner is a business entity"
    return None, {}, "Residential"


def _detail_props(cv: CivilViewClient, cv_id: str) -> dict:
    d = parse_detail(cv._get(f"/Sales/SaleDetails?PropertyId={cv_id}"), cv_id)
    ex = d.extra
    # PA sheriffs list status history newest-first; keep it oldest-first like NJ.
    hist = sorted(d.status_history, key=lambda x: x[1] or "9999")
    desc = re.sub(r"\s*All costs?:?\s*\$?[\d,.]*", " ", d.description or "", flags=re.I).strip(" ,;")
    judgment = d.judgment if d.judgment is not None else money(ex.get("debt amount") or ex.get("judgment amount"))
    return {
        "court_case": d.court_case, "plaintiff": d.plaintiff, "defendant": d.defendant, "description": desc, "costs": money(re.search(r"All costs?:?\s*(\$[\d,.]+)", d.description or "", re.I).group(1)) if re.search(r"All costs?:?\s*\$[\d,.]+", d.description or "", re.I) else None,
        "judgment": judgment, "upset": d.upset, "attorney": d.attorney, "attorney_phone": d.attorney_phone,
        "parcel_text": d.parcel_text, "status_history": [list(x) for x in hist],
        "latest_status": hist[-1][0] if hist else "Scheduled", "sale_date_detail": d.sale_date,
        "township": ex.get("township") or ex.get("municipality"),
        "address_detail": d.address, "street_d": d.street,
    }


class OPA:
    def __init__(self, http: Http):
        self.http = http

    def lookup(self, accounts: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        accts = sorted({a for a in accounts if re.fullmatch(r"\d{9}", a or "")})
        for i in range(0, len(accts), 150):
            chunk = ",".join(f"'{a}'" for a in accts[i:i + 150])
            q = ("SELECT parcel_number,location,owner_1,owner_2,mailing_street,mailing_city_state,mailing_zip,category_code,"
                 "category_code_description,building_code_description,market_value,taxable_land,taxable_building,"
                 "total_livable_area,total_area,number_stories,year_built,sale_price,sale_date,zoning,"
                 "ST_Y(the_geom) lat,ST_X(the_geom) lon FROM opa_properties_public WHERE parcel_number IN (" + chunk + ")")
            for r in self.http.json(OPA_SQL, params={"q": q}).get("rows", []):
                out[r["parcel_number"]] = r
        return out

    def outlines(self, accounts: list[str]) -> dict[str, dict]:
        out = {}
        accts = sorted({a for a in accounts if re.fullmatch(r"\d{9}", a or "")})
        for i in range(0, len(accts), 100):
            chunk = ",".join(f"'{a}'" for a in accts[i:i + 100])
            q = f"SELECT brt_id, ST_AsGeoJSON(the_geom) g FROM pwd_parcels WHERE brt_id IN ({chunk})"
            try:
                for r in self.http.json(OPA_SQL, params={"q": q}).get("rows", []):
                    if r.get("g"):
                        out[r["brt_id"]] = json.loads(r["g"])
            except Exception as e:  # noqa: BLE001
                log.warning("Philadelphia parcel outlines failed: %s", e)
        return out


def _opa_props(o: dict) -> dict:
    sd = o.get("sale_date")
    return {
        "owner": " / ".join(x for x in [o.get("owner_1"), o.get("owner_2")] if x),
        "owner_mailing": ", ".join(x for x in [o.get("mailing_street"), o.get("mailing_city_state"), o.get("mailing_zip")] if x),
        "net_value": o.get("market_value"), "land_val": o.get("taxable_land"), "imprvt_val": o.get("taxable_building"),
        "bldg_desc": " · ".join(x for x in [o.get("category_code_description"), o.get("building_code_description"),
                                            f"{int(o['total_livable_area']):,} SF" if o.get("total_livable_area") else ""] if x),
        "land_desc": " · ".join(x for x in [f"Zoning {o['zoning']}" if o.get("zoning") else "",
                                            f"{int(o['total_area']):,} SF lot" if o.get("total_area") else ""] if x),
        "calc_acre": round(o["total_area"] / 43560, 3) if o.get("total_area") else None,
        "yr_constr": int(o["year_built"]) if str(o.get("year_built") or "").isdigit() and int(o["year_built"]) > 1700 else None,
        "last_sale_price": o.get("sale_price"), "last_sale_date": str(sd)[:10] if sd else None,
        "value_label": "Market value (OPA)",
    }


def run(counties: dict[int, str] | None = None, max_details: int = 400) -> dict:
    counties = counties or COUNTIES
    http = Http(delay=0.3)
    errors: dict[str, str] = {}
    props: list[dict] = []
    seen = 0
    for cid, cname in counties.items():
        cv = CivilViewClient(delay=0.6, user_agent=http.s.headers["User-Agent"])
        try:
            rows = parse_list_all(cv._get(f"/Sales/SalesSearch?countyId={cid}"), cid)
        except Exception as e:  # noqa: BLE001
            errors[cname] = str(e)[:200]
            continue
        seen += len(rows)
        log.info("PA %s: %d open listings", cname, len(rows))
        opa, shapes = {}, {}
        if cid == 60:
            try:
                opa = OPA(http).lookup([r.get("opa #", "") for r in rows])
            except Exception as e:  # noqa: BLE001
                errors[cname + " OPA"] = str(e)[:200]
        candidates = []
        for r in rows:
            acct = r.get("opa #", "")
            o = opa.get(acct)
            if cid == 60:
                if not o:
                    continue
                grp = OPA_GROUP.get(str(o.get("category_code")))
                # Churches and vacant lots carry commercial/industrial category codes in OPA; left out for now.
                if not grp or re.search(r"HSE WORSHIP|VACANT LAND|CEMETERY", o.get("building_code_description") or "", re.I):
                    continue
                desc = (o.get("category_code_description") or "").title()
                cls = pa_class_fields(grp, o.get("category_code_description"), o.get("building_code_description"),
                                      "Philadelphia OPA category")
                candidates.append((r, "target", cls, f"OPA category {o['category_code']} ({desc})", o))
            else:
                candidates.append((r, None, None, "", None))
        if cid == 60:
            shapes = OPA(http).outlines([r.get("opa #", "") for r, *_ in candidates])
        for r, cat, cls, reason, o in candidates[:max_details]:
            try:
                d = _detail_props(cv, r["cv_id"])
            except Exception as e:  # noqa: BLE001
                errors[f"{cname} {r.get('sheriff #') or r['cv_id']}"] = str(e)[:200]
                continue
            if cid != 60:
                cat, cls, reason = classify_desc(d.get("description") or r.get("description", ""), d.get("defendant") or r.get("defendant", ""))
                if cat is None:
                    continue
            if re.search(r"vacant land", r.get("address") or "", re.I):
                continue
            street, city, zip_ = split_pa_address(r.get("address") or d.get("address_detail") or "")
            sid = r.get("sheriff #") or r.get("book & writ") or r["cv_id"]
            p = {
                "property_id": f"pa:{cid}:{sid}", "state": "PA", "category": cat, "category_reason": reason,
                **(cls or {}),
                "county": cname, "muni": d.get("township") or r.get("township") or (city.title() if city else cname),
                "street": street, "city": city, "zip": zip_,
                "sale_date": parse_date(r.get("sales date")) or d.get("sale_date_detail"),
                "sheriff_number": sid, "cv_id": r["cv_id"], "county_id": cid,
                "detail_url": CivilViewClient.detail_url(r["cv_id"]),
                "list_url": f"https://salesweb.civilview.com/Sales/SalesSearch?countyId={cid}",
                "source": f"{cname} County Sheriff (CivilView)",
            }
            p.update({k: v for k, v in d.items() if k not in ("address_detail", "street_d", "sale_date_detail", "township") and v not in (None, "", [])})
            acct = r.get("opa #")
            if o:
                p.update({k: v for k, v in _opa_props(o).items() if v not in (None, "")})
                p["parcel_id"] = acct
                p["parcel_url"] = OPA_PAGE + acct
                if o.get("lat"):
                    p["lat"], p["lon"], p["geo_source"] = round(o["lat"], 6), round(o["lon"], 6), "parcel"
                g = slim_geometry(shapes.get(acct))
                if g:
                    p["parcel_geom"] = g
            else:
                pin = re.sub(r"[^0-9A-Za-z ]", "", p.get("parcel_text") or r.get("parcel #", "")).strip()
                if pin:
                    p["parcel_id"] = p.get("parcel_text") or r.get("parcel #")
                    _county_parcel(http, cid, pin, p)
            if re.search(r"city of philadelphia|tax claim|school district", p.get("plaintiff") or "", re.I):
                p["sale_kind"] = "Tax sale"
            props.append(p)
    return {"properties": props, "seen": seen, "errors": errors}


def _county_parcel(http: Http, cid: int, pin: str, p: dict) -> None:
    try:
        if cid == 23:
            feats = arcgis_query(http, MONT_PARCELS, f"TAXPIN='{re.sub(r'[^0-9]', '', pin)}'", "TAXPIN,CALCACREAGE", geometry=True, n=3)
        elif cid == 51:
            raw = p.get("parcel_id") or pin                        # keep the hyphen: '548654220673-1'
            key = re.sub(r"-\d+$", "", re.sub(r"\s+", " ", raw).strip().split(" ")[0])   # '548654220673-1' -> '548654220673'
            feats = arcgis_query(http, LEHIGH_PARCELS, f"PIN LIKE '{key}%'", "PIN,SITUS_ADDR", geometry=True, n=3)
        else:
            return
    except Exception as e:  # noqa: BLE001
        log.warning("Parcel lookup failed for %s: %s", pin, e)
        return
    if not feats:
        return
    f = feats[0]
    if f["properties"].get("CALCACREAGE"):
        p["calc_acre"] = round(float(f["properties"]["CALCACREAGE"]), 3)
    c = centroid(f.get("geometry"))
    if c:
        p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
    g = slim_geometry(f.get("geometry"))
    if g:
        p["parcel_geom"] = g

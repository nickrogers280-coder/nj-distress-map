"""Connecticut: every pending foreclosure auction, statewide, from the Judicial Branch.

Connecticut forecloses through the courts, and every court-ordered auction is posted on one
public list (by town), with the case caption, sale date, committee (the court-appointed
seller) and the bidder's deposit. Property class, owner and assessment come from the state's
statewide CAMA + parcel layer (CT GIS Office), which also gives the lot outline.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from bs4 import BeautifulSoup

from .common import CLASS_LABELS, Http, arcgis_query, centroid, is_entity, money, norm_street, slim_geometry

log = logging.getLogger(__name__)

BASE = "https://sso.eservices.jud.ct.gov/foreclosures/Public/"
TOWNS = BASE + "PendPostbyTownList.aspx"
CAMA = ("https://services3.arcgis.com/3FL1kr7L4LvwA2Kb/ArcGIS/rest/services/"
        "Connecticut_CAMA_and_Parcel_Layer/FeatureServer/0/query")
CASE_LOOKUP = "https://civilinquiry.jud.ct.gov/GetDocket.aspx"   # the case page needs a session; link the docket search

# Docket prefix -> judicial district (Connecticut's foreclosure courts).
JD = {"AAN": "Ansonia-Milford", "DBD": "Danbury", "FBT": "Fairfield (Bridgeport)", "FST": "Stamford-Norwalk",
      "HHB": "New Britain", "HHD": "Hartford", "KNL": "New London", "LLI": "Litchfield", "MMX": "Middlesex",
      "NNH": "New Haven", "NNI": "Meriden", "TTD": "Tolland", "UWY": "Waterbury", "WWM": "Windham",
      "TSR": "Torrington", "CPL": "Complex Litigation"}

# Villages the list uses -> the town the assessor files them under.
VILLAGE = {"Amston": "Hebron", "Gales Ferry": "Ledyard", "Uncasville": "Montville", "Oakdale": "Montville",
           "Sandy Hook": "Newtown", "Unionville": "Farmington", "Jewett City": "Griswold", "Niantic": "East Lyme",
           "Moosup": "Plainfield", "Rockville": "Vernon", "Mystic": "Stonington", "Pawcatuck": "Stonington",
           "Danielson": "Killingly", "Storrs": "Mansfield", "Willimantic": "Windham", "Collinsville": "Canton",
           "Terryville": "Plymouth", "Northford": "North Branford", "Yalesville": "Wallingford",
           "Ivoryton": "Essex", "Centerbrook": "Essex", "Taftville": "Norwich", "Quaker Hill": "Waterford",
           "Broad Brook": "East Windsor", "Weatogue": "Simsbury", "Tariffville": "Simsbury",
           "Plantsville": "Southington", "Milldale": "Southington", "Kensington": "Berlin",
           "East Berlin": "Berlin", "Riverside": "Greenwich", "Cos Cob": "Greenwich", "Old Greenwich": "Greenwich",
           "Byram": "Greenwich", "Georgetown": "Redding", "Falls Village": "Canaan", "Lakeville": "Salisbury",
           "Winsted": "Winchester", "Baltic": "Sprague", "Versailles": "Sprague", "Ballouville": "Killingly",
           "North Grosvenordale": "Thompson", "Wauregan": "Plainfield", "Central Village": "Plainfield",
           "Uncasville-Montville": "Montville", "Hazardville": "Enfield", "Thompsonville": "Enfield"}


def _clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def _date(s: str) -> str | None:
    for fmt in ("%m/%d/%Y", "%b %d, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(_clean(s), fmt).date().isoformat()
        except ValueError:
            pass
    return None


def parse_towns(html: str) -> list[str]:
    return sorted({_clean(t) for t in re.findall(r'PendPostbyTownDetails\.aspx\?Town=([^"&]+)"', html)})


def parse_town(html: str, town: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.select("#cphBody_GridView1 tr")[1:]:
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue
        link = tds[4].find("a", href=True)
        pid = re.search(r"PostingId=(\d+)", link["href"]).group(1) if link else None
        if not pid:
            continue
        when = _clean(tds[1].get_text(" "))
        body = _clean(tds[3].get_text(" "))
        m = re.search(r"SALE:\s*(.*?)\s*ADDRESS:\s*(.*)$", body, re.I)
        kind, addr = (m.group(1), m.group(2)) if m else ("", body)
        out.append({"posting_id": pid, "docket": _clean(tds[2].get_text()), "sale_date": _date(when.split(" ")[0]),
                    "sale_time": " ".join(when.split(" ")[1:]), "sale_type": _clean(kind), "address": _clean(addr),
                    "list_town": town})
    return out


def parse_notice(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    g = lambda i: _clean(soup.select_one("#" + i).get_text(" ")) if soup.select_one("#" + i) else ""
    caption = g("cphBody_uEfileCaseInfo1_lblCaseCap")
    plaintiff, defendant = (caption.split(" v. ", 1) + [""])[:2] if " v. " in caption else (caption, "")
    body = g("cphBody_lblBody")
    committee = soup.select_one("#cphBody_lblCommittee")
    clines = [_clean(x) for x in committee.get_text("\n").split("\n") if _clean(x)] if committee else []
    phone = next((re.sub(r"\D", "", l) for l in clines if l.upper().startswith("PHONE")), "")
    email = next((l.split(":", 1)[1].strip() for l in clines if l.upper().startswith("EMAIL") and ":" in l), "")
    dep = re.search(r"amount of\s*\$([\d,]+(?:\.\d\d)?)", body)
    return {
        "caption": caption,
        "plaintiff": _clean(plaintiff),
        "defendant": _clean(re.sub(r"\bEt Al\b\.?", "et al.", defendant, flags=re.I)),
        "court_case": g("cphBody_uEfileCaseInfo1_hlnkDocketNo"),
        "filed": _date(g("cphBody_uEfileCaseInfo1_lblFileDate")),
        "sale_time": g("cphBody_lblSaleTime"),
        "inspection": g("cphBody_lblInsp"),
        "notice_from": _date(g("cphBody_lblNoticeFrom")),
        "deposit": money(dep.group(1)) if dep else None,
        "committee": clines[0] if clines else "",
        "committee_firm": clines[2] if len(clines) > 2 and not clines[2].upper().startswith(("P.", "PO ", "PHONE")) else "",
        "committee_phone": f"({phone[:3]}) {phone[3:6]}-{phone[6:10]}" if len(phone) >= 10 else "",
        "committee_email": email,
        "on_premises": "on the premises" in body.lower(),
    }


CAMA_FIELDS = ("Location,Town_Name,Property_City,CAMA_Link,Link,Owner,Co_Owner,Mailing_Address,Mailing_City,Mailing_State,"
               "Mailing_Zip,Assessed_Total,Assessed_Land,Assessed_Building,Appraised_Land,Appraised_Building,Land_Acres,"
               "Zone,State_Use,State_Use_Description,Living_Area,Effective_Area,Occupancy,Sale_Price,Sale_Date,AYB,Model,COG")


def split_address(addr: str, list_town: str) -> tuple[str, str, str]:
    """'56 Vine Street, Waterbury, CT 06704' -> ('56 Vine Street', 'Waterbury', '06704')."""
    a = re.sub(r"\s*(?:a/k/a|aka)\b.*$", "", addr, flags=re.I)
    z = re.search(r"\b(0\d{4})\b", a)
    a = re.sub(r"\s+(?:Unit|Apt\.?|Apartment|Suite|Ste\.?|#)\s*[\w-]+", "", a, flags=re.I)
    parts = [p.strip() for p in re.split(r",", re.sub(r"\b(CT|Connecticut)\b\.?\s*\d{0,5}(-\d{4})?\s*$", "", a, flags=re.I)) if p.strip()]
    street = parts[0] if parts else a
    city = parts[1] if len(parts) > 1 else list_town
    m = re.match(r"(.*?)\s+(" + re.escape(list_town) + r")\s*$", street, re.I)
    if len(parts) == 1 and m:
        street, city = m.group(1), m.group(2)
    street = re.sub(r",?\s*(Unit|Apt|#)\s*[\w-]+\s*$", "", street, flags=re.I).strip()
    return street, city, z.group(1) if z else ""


class CTParcels:
    def __init__(self, http: Http):
        self.http = http

    def lookup(self, street: str, town: str) -> tuple[dict | None, dict | None]:
        s = norm_street(street)
        m = re.match(r"(\d+)[A-Z]?(?:\s*-\s*\d+)?\s+(.*)", s)
        if not m:
            return None, None
        num, name = m.group(1), m.group(2)
        town = VILLAGE.get(town.strip().title(), town.strip())
        first = name.split()[0] if name.split() else ""
        q = lambda where: arcgis_query(self.http, CAMA, where, CAMA_FIELDS, geometry=True, n=25)
        safe = lambda x: x.replace("'", "''")
        rows = []
        for where in (f"Town_Name='{safe(town)}' AND Location LIKE '{num} {safe(first)}%'",
                      f"Property_City='{safe(town)}' AND Location LIKE '{num} {safe(first)}%'"):
            try:
                rows = q(where)
            except Exception as e:  # noqa: BLE001
                log.warning("CT parcel lookup failed for %s, %s: %s", street, town, e)
                return None, None
            if rows:
                break
        if not rows:
            return None, None

        def score(f):
            loc = norm_street(f["properties"].get("Location"))
            return (loc == s, loc.startswith(f"{num} {name}"), f["properties"].get("Assessed_Total") or 0)
        best = max(rows, key=score)
        return best["properties"], best.get("geometry")


def classify(sale_type: str, cama: dict | None, defendant: str) -> tuple[str | None, str | None, str]:
    """-> (category, prop_class, reason). category None = not tracked."""
    st = (sale_type or "").lower()
    if cama:
        code = str(cama.get("State_Use") or "").split(".")[0].lstrip("0")
        desc = re.sub(r"\s+", " ", (cama.get("State_Use_Description") or "").strip())
        dl = desc.lower()
        units = cama.get("Occupancy") or 0
        units = units if isinstance(units, (int, float)) else 0
        label = f"Assessor use {code or '?'} ({desc or 'no description'})"
        if re.search(r"vacant|\bland\b|undev", dl) and not re.search(r"comm|\bcom\b|ind", dl) or (code.startswith("5") and not desc):
            if "commercial" in st:
                return "possible", None, f"Court notice says commercial; assessor lists vacant land ({desc or code})"
            return None, None, "Vacant land"
        if re.search(r"apart|apt|multi|(?:5|6|7|8|9)\+? ?(?:fam|unit)", dl) or units >= 5:
            return "target", "4C", label + (f", {int(units)} units" if units else "")
        if re.search(r"mixed|mix use", dl):
            return "target", "4A", label
        if re.search(r"indust|\bind\b|manuf|whse|warehouse|factory|\bmfg\b", dl):
            return "target", "4B", label
        if re.search(r"commer|\bcom\b|retail|office|\bofc\b|store|shop|hotel|motel|restaur|park(?:ing)? lot|garage|"
                     r"\bbank\b|auto|gas sta|service|nursing|daycare|club|theat|marina|medical", dl):
            return "target", "4A", label
        if not re.search(r"res|family|condo|dwell|single|two|three|four|1-|2-|3-", dl):
            if code[:1] == "2":
                return "target", "4A", label
            if code[:1] == "3":
                return "target", "4B", label
        if "commercial" in st or "mixed" in st or "office" in st or "industrial" in st:
            return "possible", None, f"Court notice says {sale_type.lower()}; assessor lists {desc.lower() or 'residential'}"
        return None, None, f"Residential ({desc or code})"
    if re.search(r"commercial|industrial|mixed|apartment|multi", st):
        return "possible", None, f"Court notice says {sale_type.lower()}; no assessor match"
    if is_entity(defendant) and not re.search(r"condo|single|residential", st):
        return "possible", None, "No assessor match; owner is a business entity"
    return None, None, "Residential"


def _cama_props(c: dict) -> dict:
    sd = c.get("Sale_Date")
    return {
        "owner": c.get("Owner"), "owner_mailing": ", ".join(x for x in [c.get("Mailing_Address"), c.get("Mailing_City"),
                                                                       c.get("Mailing_State"), c.get("Mailing_Zip")] if x),
        "net_value": c.get("Assessed_Total"),
        "appraised_value": (c.get("Appraised_Land") or 0) + (c.get("Appraised_Building") or 0) or None,
        "land_val": c.get("Assessed_Land"), "imprvt_val": c.get("Assessed_Building"),
        "calc_acre": c.get("Land_Acres") or None, "yr_constr": c.get("AYB") or None,
        "bldg_desc": " · ".join(x for x in [c.get("State_Use_Description"), c.get("Model"),
                                            f"{int(c['Living_Area']):,} SF" if c.get("Living_Area") else ""] if x),
        "land_desc": f"Zone {c['Zone']}" if c.get("Zone") else "",
        "last_sale_price": c.get("Sale_Price") or None, "last_sale_date": str(sd)[:10] if sd else None,
        "parcel_id": c.get("CAMA_Link") or c.get("Link"), "muni": c.get("Town_Name"), "region": c.get("COG"),
        "use_code": c.get("State_Use"), "use_desc": c.get("State_Use_Description"),
    }


def run(http: Http | None = None, limit_towns: list[str] | None = None) -> dict:
    """All pending CT foreclosure auctions, classified. Returns {"properties": [...], "seen": n, "errors": {}}."""
    http = http or Http(delay=0.4)
    parcels = CTParcels(http)
    errors: dict[str, str] = {}
    towns = limit_towns or parse_towns(http.get(TOWNS).text)
    rows = []
    for t in towns:
        try:
            rows += parse_town(http.get(BASE + "PendPostbyTownDetails.aspx", params={"Town": t}).text, t)
        except Exception as e:  # noqa: BLE001
            errors[t] = str(e)[:200]
    log.info("CT: %d pending auctions in %d towns", len(rows), len(towns))
    props = []
    for r in rows:
        street, city, zip_ = split_address(r["address"], r["list_town"])
        if re.search(r"vacant land|unimproved|land only", r["sale_type"], re.I):
            continue
        cama, geom = parcels.lookup(street, city)
        cat, cls, reason = classify(r["sale_type"], cama, "")
        if cat is None and not re.search(r"commercial|mixed|industrial|apartment|multi", r["sale_type"], re.I):
            # Residential by both the notice and the assessor: skip the notice fetch.
            continue
        try:
            n = parse_notice(http.get(BASE + "PendPostDetailPublic.aspx", params={"PostingId": r["posting_id"]}).text)
        except Exception as e:  # noqa: BLE001
            errors[r["posting_id"]] = str(e)[:200]
            n = {}
        cat, cls, reason = classify(r["sale_type"], cama, n.get("defendant", ""))
        if cat is None:
            continue
        p = {
            "property_id": f"ct:{r['docket']}:{norm_street(street)}",
            "state": "CT", "category": cat, "category_reason": reason, "prop_class": cls,
            "class_label": CLASS_LABELS.get(cls) if cls else (r["sale_type"].title() or None),
            "county": JD.get(r["docket"][:3], r["docket"][:3]) + " J.D.",
            "street": street, "city": city, "zip": zip_, "muni": VILLAGE.get(city.title(), city.title()),
            "sale_date": r["sale_date"], "sale_time": n.get("sale_time") or r["sale_time"],
            "latest_status": "Scheduled", "status_history": [["Scheduled", r["sale_date"]]],
            "sheriff_number": r["posting_id"], "court_case": n.get("court_case") or r["docket"],
            "plaintiff": n.get("plaintiff"), "defendant": n.get("defendant"),
            "deposit": n.get("deposit"), "attorney": n.get("committee"), "attorney_firm": n.get("committee_firm"),
            "attorney_phone": n.get("committee_phone"), "attorney_email": n.get("committee_email"),
            "attorney_role": "Committee (court-appointed seller)", "filed": n.get("filed"),
            "inspection": n.get("inspection"), "notice_type": r["sale_type"],
            "detail_url": BASE + "PendPostDetailPublic.aspx?PostingId=" + r["posting_id"],
            "case_url": CASE_LOOKUP, "source": "CT Judicial Branch pending foreclosure sales",
        }
        if cama:
            p.update({k: v for k, v in _cama_props(cama).items() if v not in (None, "")})
            p["muni"] = cama.get("Town_Name") or p["muni"]
        # Connecticut's own terms: the state use-code group and the assessor's description.
        code = str((cama or {}).get("State_Use") or "").split(".")[0].lstrip("0")
        ct_group = {"2": "Commercial", "3": "Industrial", "1": "Residential", "4": "Public utility", "5": "Vacant land",
                    "6": "Use assessment"}.get(code[:1]) if code else None
        p.update({"pa_group": {"4A": "Commercial", "4B": "Industrial", "4C": "Apartments"}.get(cls or "", ""),
                  "prop_class": ct_group or ("Mixed use" if "mixed" in (r["sale_type"] or "").lower() else None),
                  "class_label": f"{code} {(cama or {}).get('State_Use_Description') or ''}".strip() if cama else (r["sale_type"].title() or None),
                  "class_system": "Connecticut state use code (town assessor, via CT GIS Office CAMA)" if cama else "Court notice sale type"})
        if cama and cama.get("Appraised_Land") is not None:
            p["appraised_value"] = (cama.get("Appraised_Land") or 0) + (cama.get("Appraised_Building") or 0) + (cama.get("Appraised_Outbuilding") or 0)
            p["value_label"] = "Assessed value (70% of appraisal)"
        g = slim_geometry(geom)
        c = centroid(geom)
        if c:
            p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
        if g:
            p["parcel_geom"] = g
        props.append(p)
    return {"properties": props, "seen": len(rows), "errors": errors}

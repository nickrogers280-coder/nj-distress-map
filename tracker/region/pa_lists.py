"""Small-county sheriff sale lists published as a PDF, a spreadsheet or a shared document.

  Mercer    Sheriff.Sale.Listing.pdf: one block per writ (number, status, "Property known as",
            judgment, defendants, attorney, plaintiff).
  Wyoming   Google Sheet linked from the sheriff page (sale date, time, defendant, parcel, address,
            municipality, acres, judgment, attorney, status).
  Union     "Pending Sheriff Sales" Google Doc on the sheriff's Google Site: sale-date headings, then
            defendant / attorney / address rows.

None of these lists describe the building. Wyoming's parcels carry the county's property type, so those
are classified in the county's terms; elsewhere a sale is kept for review when the first-named defendant
is a business. Every listing is then placed on its county parcel (pa_snap).
"""
from __future__ import annotations

import csv
import io
import logging
import re
import subprocess
import tempfile
from datetime import date, datetime

from .common import Http, first_party_entity, money
from .pa import pa_class_fields
from .pa_parcels import PAParcels, apply

log = logging.getLogger(__name__)

MERCER = "https://www.mercercountypa.gov/sheriff/divisions/Sheriff.Sale.Listing.pdf"
WYOMING_PAGE = "https://wyomingcountypa.gov/sheriff/sales/"
UNION_PAGE = "https://sites.google.com/unionco.org/unioncountysheriffsoffice/services/writ-of-execution/pending-sheriff-sales"
_MONTHS = "JANUARY|FEBRUARY|MARCH|APRIL|MAY|JUNE|JULY|AUGUST|SEPTEMBER|OCTOBER|NOVEMBER|DECEMBER"


def _addr(s: str) -> tuple[str, str, str]:
    """'656 CONNEAUT LAKE ROAD, GREENVILLE PA 16125' -> (street, city, zip)."""
    s = re.sub(r"\s+", " ", s or "").strip(" ,")
    m = re.match(r"(.+?),?\s+([A-Z][A-Z .'-]+?),?\s+PA\.?\s*(\d{5})?$", s, re.I)
    if m and "," in s:
        street, city = s.rsplit(",", 1)
        cm = re.match(r"\s*(.+?)\s+PA\.?\s*(\d{5})?$", city, re.I)
        return street.strip().title(), (cm.group(1) if cm else city).strip().upper(), (cm.group(2) or "") if cm else ""
    if m:
        return m.group(1).title(), m.group(2).strip().upper(), m.group(3) or ""
    return s.title(), "", ""


def parse_mercer(text: str) -> list[dict]:
    m = re.search(r"updated\s+\w+,\s+(\w+ \d{1,2}, \d{4})", text)
    listed = datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat() if m else None
    out = []
    for block in re.split(r"-{20,}", text):
        g = lambda k: (re.search(rf"(?m)^\s*{k}\s{{2,}}(.+)", block) or [None, ""])[1].strip()
        if not g("Writ of Execution Number"):
            continue
        street, city, zip_ = _addr(g("Property known as"))
        out.append({"docket": g("Writ of Execution Number"), "status": g("Status").title(), "street": street, "city": city,
                    "zip": zip_, "judgment": money(g("Judgment")), "defendant": g(r"Defendant\(s\)"),
                    "attorney": g("Attorney for the Plaintiff"), "plaintiff": g("Plaintiff"), "listed": listed})
    return out


def parse_wyoming(csv_text: str) -> list[dict]:
    rows = list(csv.reader(io.StringIO(csv_text)))
    hdr = next((i for i, r in enumerate(rows) if r and r[0].strip().lower() == "sale date"), None)
    if hdr is None:
        return []
    keys = [k.strip().lower() for k in rows[hdr]]
    out = []
    for r in rows[hdr + 1:]:
        d = dict(zip(keys, (c.strip() for c in r)))
        if not re.match(r"\d{1,2}/\d{1,2}/\d{4}", d.get("sale date", "")):
            continue
        a = re.sub(r"\s+", " ", d.get("address", "")).strip()
        muni = re.sub(r"\s+", " ", d.get("municipality") or "").strip()
        zm = re.search(r"\s+PA\s+(\d{5})\s*$", a)
        body = a[:zm.start()] if zm else a
        # The street runs until the municipality or a town name; take the leading number + street words.
        sm = re.match(r"(\d[\w-]*\s+.+?\b(?:ROAD|RD|STREET|ST|AVENUE|AVE|LANE|LN|DRIVE|DR|WAY|COURT|CT|PIKE|HIGHWAY|HWY|"
                      r"BOULEVARD|BLVD|PLACE|PL|CIRCLE|CIR|TRAIL|TERRACE|ROUTE|RT|SR\s*\d+|HILL|RUN)\b)\s*(.*)$", body, re.I)
        street, town = (sm.group(1), sm.group(2)) if sm else (body.replace(muni, "").strip(), "")
        am = (street, town or muni, zm.group(1) if zm else "")
        out.append({"sale_date": datetime.strptime(d["sale date"], "%m/%d/%Y").date().isoformat(),
                    "defendant": d.get("defendant"), "parcel": d.get("parcel_no"),
                    "street": am[0].title(), "city": am[1].strip().upper(), "zip": am[2], "muni": muni.title(),
                    "judgment": money(d.get("judgement", "")), "attorney": d.get("attorney"),
                    "status": (d.get("status") or "").title()})
    return out


def parse_union(text: str) -> list[dict]:
    out, sale = [], None
    lines = [l.rstrip() for l in text.replace("\ufeff", "").splitlines()]
    i = 0
    while i < len(lines):
        l = lines[i]
        m = re.match(rf"\s*({_MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})", l, re.I)
        if m:
            sale = datetime.strptime(f"{m.group(1).title()} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat()
        elif l.strip() and sale:
            cols = [c.strip() for c in re.split(r"\s{3,}", l.strip()) if c.strip()]
            if len(cols) >= 3:
                name = cols[0]
                # A name that wraps onto the line above ("KALEISHA M. WRIGHT &" / "DAKOTA WRIGHT  RAS ...").
                if out and i > 0 and lines[i - 1].strip().endswith("&") and len(re.split(r"\s{3,}", lines[i - 1].strip())) == 1:
                    name = lines[i - 1].strip() + " " + name
                street, _, town = cols[-1].partition(",")
                out.append({"sale_date": sale, "defendant": name, "attorney": cols[1], "street": street.strip().title(),
                            "city": town.strip().upper(), "status": "Scheduled"})
        i += 1
    return out


def _pdf_text(http: Http, url: str) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(http.get(url).content)
        f.flush()
        return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=120).stdout


def mercer(http: Http) -> list[dict]:
    return parse_mercer(_pdf_text(http, MERCER))


def wyoming(http: Http) -> list[dict]:
    html = http.get(WYOMING_PAGE).text
    m = re.search(r'href="(https://docs\.google\.com/spreadsheets/d/[^/"]+)', html)
    if not m:
        raise RuntimeError("No current-sales spreadsheet linked")
    return parse_wyoming(http.get(m.group(1) + "/export?format=csv").text)


def union(http: Http) -> list[dict]:
    html = http.get(UNION_PAGE).text
    m = re.search(r"docs\.google\.com/document/d/([A-Za-z0-9_-]+)", html)
    if not m:
        raise RuntimeError("No pending-sales document linked")
    return parse_union(http.get(f"https://docs.google.com/document/d/{m.group(1)}/export?format=txt").text)


WASHINGTON = "https://services2.arcgis.com/LgK9DpUhNjdU0HLy/arcgis/rest/services/SheriffsSaleData/FeatureServer/1/query"
WASHINGTON_PAGE = "https://www.washingtoncopa.gov/sheriff/sale"


def washington(http: Http) -> list[dict]:
    """The sheriff's own sale map data (ArcGIS), with the sheriff's description of the improvements."""
    d = http.json(WASHINGTON, params={"where": "activeStatus='active'", "returnGeometry": "true", "outSR": "4326", "f": "json",
                                      "outFields": "docket,title,improvements,judgement,location_address,location_postal,"
                                                   "location_zip_text,location_municipality,sale_date,stayed_status,parcels1,"
                                                   "attorney,handbill_link"})
    out = []
    for f in d.get("features") or []:
        a, g = f["attributes"], f.get("geometry") or {}
        plaintiff, _, defendant = (a.get("title") or "").partition(" Vs ")
        out.append({"docket": a.get("docket"), "improvements": (a.get("improvements") or "").strip(),
                    "judgment": a.get("judgement"), "street": (a.get("location_address") or "").strip(),
                    "city": (a.get("location_postal") or "").strip().upper(), "zip": a.get("location_zip_text"),
                    "muni": a.get("location_municipality"), "parcel": a.get("parcels1"), "attorney": a.get("attorney"),
                    "plaintiff": plaintiff.strip(), "defendant": defendant.strip(),
                    "sale_date": datetime.utcfromtimestamp(a["sale_date"] / 1000).date().isoformat() if a.get("sale_date") else None,
                    "status": "Stayed" if (a.get("stayed_status") or "").strip() else "Scheduled",
                    "url": a.get("handbill_link"), "lat": g.get("y"), "lon": g.get("x")})
    return out


SOURCES = {"Mercer": (mercer, MERCER), "Wyoming": (wyoming, WYOMING_PAGE), "Union": (union, UNION_PAGE),
           "Washington": (washington, WASHINGTON_PAGE)}


def run(counties: list[str] | None = None) -> dict:
    http = Http(delay=0.3)
    parcels = PAParcels(http)
    props, errors, seen = [], {}, 0
    today = date.today().isoformat()
    for county in counties or list(SOURCES):
        fn, page = SOURCES[county]
        try:
            rows = fn(http)
        except Exception as e:  # noqa: BLE001
            errors[county] = str(e)[:200]
            continue
        for r in rows:
            seen += 1
            if re.match(r"Stayed|Sold|Cancel|Settled|Withdrawn|Bankrupt", r.get("status") or "", re.I):
                continue
            sd = r.get("sale_date") or (r.get("listed") if (r.get("listed") or "") >= today else None)
            if sd and sd < today:
                continue
            info, geom = (None, None)
            if r.get("improvements"):
                from .pa_notices import classify as notice_class
                grp, why = notice_class(r["improvements"], r.get("defendant") or "")
                if grp is None:
                    continue
                r["_class"] = (grp, why)
            if parcels.covered(county) and not r.get("_class"):
                try:
                    info, geom = parcels.lookup(county, r.get("street", ""), r.get("parcel"))
                except Exception as e:  # noqa: BLE001
                    log.warning("%s parcel lookup: %s", county, e)
            entity = first_party_entity(r.get("defendant") or "")
            if r.get("_class"):
                cat, reason = ("target" if r["_class"][0] else "possible"), r["_class"][1]
            elif info and info.get("group"):
                cat, reason = "target", f"{county} County class {info.get('native_class') or info['group']}"
            elif info and info.get("native_class") and not entity:
                continue                          # the county calls it residential / land
            elif entity:
                cat, reason = "possible", "List doesn't describe the property; owner is a business entity"
            else:
                continue
            p = {"property_id": f"pa:{county.lower()}:{r.get('docket') or r.get('parcel') or r.get('street')}", "state": "PA",
                 "county": county, "category": cat, "category_reason": reason,
                 **pa_class_fields("", None, None, "No county class online"),
                 "street": r.get("street"), "city": r.get("city"), "zip": r.get("zip"), "muni": r.get("muni") or (r.get("city") or "").title(),
                 "sale_date": sd, "latest_status": "Scheduled" if not r.get("status") or r["status"] in ("Sale", "Active") else r["status"],
                 "status_history": [["Scheduled", sd]], "defendant": r.get("defendant"), "plaintiff": r.get("plaintiff"),
                 "attorney": r.get("attorney"), "judgment": r.get("judgment"), "docket": r.get("docket"),
                 "parcel_id": r.get("parcel"), "list_url": page, "source": f"{county} County Sheriff (sale list)"}
            if info:
                apply(p, info, geom)
            if r.get("_class") and r["_class"][0]:
                p.update(pa_class_fields(r["_class"][0], r["_class"][0], r.get("improvements"), "Sheriff's description of the improvements"))
            if r.get("lat") is not None:
                p.update({"lat": round(r["lat"], 6), "lon": round(r["lon"], 6), "geo_source": "address"})
            if r.get("url"):
                p["detail_url"] = r["url"]
            props.append({k: v for k, v in p.items() if v not in (None, "")} | {"pa_group": p.get("pa_group", "")})
    return {"properties": props, "seen": seen, "errors": errors}

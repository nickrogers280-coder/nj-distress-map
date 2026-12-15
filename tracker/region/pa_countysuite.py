"""Pennsylvania sheriff sales on CountySuite "Sheriff Sale Listing" portals.

York, Lancaster, Dauphin, Blair and Butler sheriffs (and others) publish each sale date's list on the
same CountySuite portal: case #, plaintiff vs. defendant, attorney and phone, property address and
municipality, judgment, and status (scheduled / postponed / stayed / cancelled / sold) with its date.
Each listing's handbill PDF gives the parcel number (UPI) when the address alone doesn't match.
"""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from datetime import date, datetime, timedelta

from bs4 import BeautifulSoup

from .common import Http, is_entity, money
from .pa import pa_class_fields
from .pa_parcels import PAParcels, apply

log = logging.getLogger(__name__)

PORTALS = {
    "York": "https://attorneyportal.yorkcountypa.gov/Sheriff.SaleListing",
    "Lancaster": "https://portal.lancaster.pa.countysuite-azuregov.us/sheriff.salelisting",
    "Dauphin": "https://sheriffportal.dauphinc.org/SaleListing",
    "Blair": "https://sheriffsale.blairco.org/sheriff.salelisting",
    "Butler": "https://civil.co.butler.pa.us/sheriff.salelisting",
}
CLOSED = re.compile(r"cancel|withdr|discontinu|satisf|bankrupt.*dismiss|vacat", re.I)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip()


def sale_dates(html: str) -> list[tuple[str, str]]:
    """[(SaleId, 'YYYY-MM-DD')] from the sale date picker."""
    m = re.search(r'<select[^>]*id="SaleId"[^>]*>(.*?)</select>', html, re.S)
    out = []
    for opt in re.findall(r"<option([^>]*)>([^<]+)</option>", m.group(1) if m else ""):
        v = re.search(r'value="(\d+)"', opt[0])
        try:
            d = datetime.strptime(_clean(opt[1]), "%A, %B %d, %Y").date().isoformat()
        except ValueError:
            continue
        if v:
            out.append((v.group(1), d))
    return out


def parse_rows(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 6:
            continue
        lines = lambda td: [_clean(x) for x in td.get_text("\n").split("\n") if _clean(x)]
        parts = lines(tds[1])
        vs = [i for i, x in enumerate(parts) if x.lower().startswith("vs")]
        plaintiff = " ".join(parts[:vs[0]]) if vs else (parts[0] if parts else "")
        defendant = "; ".join(parts[vs[0] + 1:]) if vs else "; ".join(parts[1:])
        att = lines(tds[2])
        addr = lines(tds[3])
        st = _clean(tds[5].get_text(" "))
        sm = re.match(r"(.*?)\s*\((\d{1,2}/\d{1,2}/\d{4})\)", st)
        link = tr.find("a", href=re.compile(r"Poster/\d+"))
        out.append({
            "case": _clean(tds[0].get_text()), "plaintiff": plaintiff, "defendant": defendant,
            "attorney": att[0] if att else "", "attorney_phone": next((x for x in att[1:] if re.search(r"\d{3}.\d{3}.\d{4}", x)), ""),
            "street": addr[0] if addr else "", "cityline": addr[1] if len(addr) > 1 else "", "muni": addr[2] if len(addr) > 2 else "",
            "judgment": money(tds[4].get_text()), "status": _clean(sm.group(1)) if sm else st,
            "status_date": datetime.strptime(sm.group(2), "%m/%d/%Y").date().isoformat() if sm else None,
            "poster": link["href"] if link else None,
        })
    return out


def handbill_text(http: Http, base: str, poster: str) -> str:
    root = re.match(r"(https?://[^/]+)", base).group(1)
    try:
        pdf = http.get(root + poster).content
    except Exception:  # noqa: BLE001
        return ""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(pdf)
        f.flush()
        try:
            return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=60).stdout
        except Exception:  # noqa: BLE001
            return ""


def run(portals: dict[str, str] | None = None, lookback_days: int = 7) -> dict:
    portals = portals or PORTALS
    http = Http(delay=0.5)
    parcels = PAParcels(http)
    props, errors, seen = [], {}, 0
    since = (date.today() - timedelta(days=lookback_days)).isoformat()
    for county, base in portals.items():
        try:
            first = http.get(base + "/PropertySales").text
            dates = [(i, d) for i, d in sale_dates(first) if d >= since]
        except Exception as e:  # noqa: BLE001
            errors[county] = str(e)[:200]
            continue
        n = 0
        for sale_id, sale_day in dates:
            try:
                html = http.get(base + "/PropertySales/SaleListingDetails",
                                params={"activeOnly": "false", "crierSort": "false", "id": sale_id,
                                        "searchAllSales": "false", "searchText": ""}).text
            except Exception as e:  # noqa: BLE001
                errors[f"{county} {sale_day}"] = str(e)[:200]
                continue
            for r in parse_rows(html):
                n += 1
                if CLOSED.search(r["status"]):
                    continue
                m = re.match(r"(.*?),?\s+PA\.?\s*(\d{5})?", r["cityline"])
                city, zip_ = (m.group(1), m.group(2) or "") if m else (r["cityline"], "")
                info, geom = parcels.lookup(county, r["street"])
                upi = None
                if not info and r["poster"] and (parcels.covered(county) or is_entity(r["defendant"])):
                    txt = handbill_text(http, base, r["poster"])
                    um = re.search(r"(?:UPI|PARCEL|TAX ?(?:MAP|PARCEL|ID))\s*(?:#|NO\.?|NUMBER)?\s*:?\s*([0-9A-Z][0-9A-Z.\-]{5,})", txt, re.I)
                    upi = um.group(1) if um else None
                    if upi and parcels.covered(county):
                        info, geom = parcels.lookup(county, "", upi)
                if info and parcels.has_class(county):
                    if not info.get("group"):
                        continue
                    cat, reason = "target", info["class_system"]
                elif is_entity(r["defendant"]):
                    cat, reason = "possible", "No county property class online; owner is a business entity"
                else:
                    continue
                status = r["status"] or "Scheduled"
                if re.match(r"^\$[\d,.]+$", status) or re.match(r"(?i)^(active|not available)$", status):
                    status = "Scheduled"
                elif re.match(r"(?i)^active\s*\(p\)$", status):
                    status = "Postponed"
                p = {
                    "property_id": f"pa:cs:{county}:{r['case']}", "state": "PA", "category": cat, "category_reason": reason,
                    **pa_class_fields("", None, None, ""), "county": county,
                    "muni": r["muni"].title() or city.title() or county, "street": r["street"].title(), "city": city.upper(), "zip": zip_,
                    "sale_date": r["status_date"] if re.search(r"postpon|continu|resched", status, re.I) and r["status_date"] else sale_day,
                    "sheriff_number": r["case"], "court_case": r["case"], "plaintiff": r["plaintiff"], "defendant": r["defendant"],
                    "judgment": r["judgment"], "attorney": r["attorney"], "attorney_phone": r["attorney_phone"],
                    "latest_status": status, "status_history": [["Listed for sheriff sale", sale_day]] +
                                                               ([[status, r["status_date"]]] if r["status_date"] else []),
                    "parcel_id": upi, "detail_url": (re.match(r"(https?://[^/]+)", base).group(1) + r["poster"]) if r["poster"] else base + "/PropertySales",
                    "list_url": base + "/PropertySales", "source": f"{county} County Sheriff sale listing (CountySuite)",
                }
                apply(p, info, geom)
                props.append({k: v for k, v in p.items() if v not in ("", None) or k in ("pa_group",)})
        seen += n
        log.info("PA %s (CountySuite): %d listings on %d upcoming sale dates", county, n, len(dates))
    return {"properties": props, "seen": seen, "errors": errors}

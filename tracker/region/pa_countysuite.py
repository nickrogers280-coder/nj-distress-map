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

from .common import Http, first_party_entity, is_entity, money
from .pa import pa_class_fields
from .pa_parcels import PAParcels, apply

log = logging.getLogger(__name__)

PORTALS = {
    "York": "https://attorneyportal.yorkcountypa.gov/Sheriff.SaleListing",
    "Lancaster": "https://portal.lancaster.pa.countysuite-azuregov.us/sheriff.salelisting",
    "Dauphin": "https://sheriffportal.dauphinc.org/SaleListing",
    "Blair": "https://sheriffsale.blairco.org/sheriff.salelisting",
    "Lycoming": "https://salelisting.lyco.org/",
    "Susquehanna": "https://sheriff.susqco.com/sheriff.salelisting/",
    "Venango": "https://sheriff.co.venango.pa.us/Sheriff.SaleListing",
    "Huntingdon": "http://salelisting.huntingdoncounty.net/SaleListing",
    "Centre": "https://civil.centrecountypa.gov/sheriff.salelisting",
    "Crawford": "https://www2.crawfordcountypa.net/Sheriff.SaleListing",
    "Butler": "https://civil.co.butler.pa.us/sheriff.salelisting",
    "Erie": "https://portal.erie.pa.countysuite-azuregov.us/sheriff.salelisting",
    "Greene": "https://www.greenecountypa.gov/SaleListing",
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
        sm = re.match(r"(.*?)\s*\(\s*(\d{1,2}/\d{1,2}/\d{4})\s*\)", st)
        link = tr.find("a", href=re.compile(r"Poster/\d+"))
        out.append({
            "case": _clean(tds[0].get_text()), "plaintiff": plaintiff, "defendant": defendant,
            "attorney": att[0] if att else "", "attorney_phone": next((x for x in att[1:] if re.search(r"\d{3}.\d{3}.\d{4}", x)), ""),
            "street": addr[0] if addr else "", "cityline": addr[1] if len(addr) > 1 else "",
            "muni": addr[2] if len(addr) > 2 and not addr[2].upper().startswith("UPI") else "",
            "judgment": money(tds[4].get_text()), "status": _clean(sm.group(1)) if sm else st,
            "status_date": datetime.strptime(sm.group(2), "%m/%d/%Y").date().isoformat() if sm else None,
            "poster": link["href"] if link else None,
            "upi": next((re.sub(r"^UPI#?:?\s*", "", x) for x in addr if x.upper().startswith("UPI")), None),
        })
    return out


BERKS = "https://sheriffsale.countyofberks.com/"


def berks_pages(http: Http, since: str, horizon_days: int = 200) -> list[tuple[str, str]]:
    """[(sale date, listing html)] for Berks' older (WebForms) CountySuite portal; dates switch by postback."""
    from bs4 import BeautifulSoup
    first = http.get(BERKS).text
    soup = BeautifulSoup(first, "lxml")
    sel = soup.find("select", id="ddlSaleDates")
    until = (date.today() + timedelta(days=horizon_days)).isoformat()
    out = []
    for opt in sel.find_all("option") if sel else []:
        try:
            d = datetime.strptime(_clean(opt.get_text()), "%A, %B %d, %Y").date().isoformat()
        except ValueError:
            continue
        if d < since or d > until:
            continue
        if opt.has_attr("selected"):
            out.append((d, first))
            continue
        form = {i["name"]: i.get("value", "") for i in soup.select("input[type=hidden]") if i.get("name")}
        cat = soup.find("select", id="ddlSaleCategory")
        copt = cat.find("option", selected=True) if cat else None
        form.update({"__EVENTTARGET": "ddlSaleDates", "__EVENTARGUMENT": "", "ddlSaleDates": opt.get("value", ""),
                     "ddlSaleCategory": copt.get("value", "") if copt else ""})
        try:
            r = http.s.post(BERKS, data=form, timeout=60)
            r.raise_for_status()
            out.append((d, r.text))
        except Exception as e:  # noqa: BLE001
            log.warning("Berks %s failed: %s", d, e)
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


def run(portals: dict[str, str] | None = None, lookback_days: int = 7, include_berks: bool = True) -> dict:
    portals = PORTALS if portals is None else portals
    http = Http(delay=0.5)
    parcels = PAParcels(http)
    props, errors, seen = [], {}, 0
    since = (date.today() - timedelta(days=lookback_days)).isoformat()
    if include_berks:
        portals = {**portals, "Berks": BERKS}
    for county, base in portals.items():
        pages = []
        try:
            if county == "Berks":
                pages = berks_pages(http, since)
            else:
                first = http.get(base + "/PropertySales").text
                for sale_id, sale_day in [(i, d) for i, d in sale_dates(first) if d >= since]:
                    try:
                        pages.append((sale_day, http.get(base + "/PropertySales/SaleListingDetails",
                                                         params={"activeOnly": "false", "crierSort": "false", "id": sale_id,
                                                                 "searchAllSales": "false", "searchText": ""}).text))
                    except Exception as e:  # noqa: BLE001
                        errors[f"{county} {sale_day}"] = str(e)[:200]
        except Exception as e:  # noqa: BLE001
            errors[county] = str(e)[:200]
            continue
        n = 0
        dates = pages
        for sale_day, html in pages:
            for r in parse_rows(html):
                n += 1
                if CLOSED.search(r["status"]):
                    continue
                m = re.match(r"(.*?),?\s+PA\.?\s*(\d{5})?", r["cityline"])
                city, zip_ = (m.group(1), m.group(2) or "") if m else (r["cityline"], "")
                upi = r.get("upi")
                info, geom = parcels.lookup(county, r["street"], upi)
                if not info and r["poster"] and (parcels.covered(county) or first_party_entity(r["defendant"])):
                    txt = handbill_text(http, base, r["poster"])
                    um = re.search(r"(?:UPI|PARCEL|TAX ?(?:MAP|PARCEL|ID))\s*(?:#|NO\.?|NUMBER)?\s*:?\s*([0-9A-Z][0-9A-Z.\-]{5,})", txt, re.I)
                    upi = um.group(1) if um else None
                    if upi and parcels.covered(county):
                        info, geom = parcels.lookup(county, "", upi)
                if info and parcels.has_class(county):
                    if not info.get("group"):
                        continue
                    cat, reason = "target", info["class_system"]
                elif first_party_entity(r["defendant"]):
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
    # A postponed case is listed on both its old and new sale dates; keep the latest listing.
    best: dict[str, dict] = {}
    for p in props:
        q = best.get(p["property_id"])
        if q is None or (p.get("sale_date") or "") >= (q.get("sale_date") or ""):
            best[p["property_id"]] = p
    return {"properties": list(best.values()), "seen": seen, "errors": errors}

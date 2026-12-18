"""Connecticut municipal tax sales (tax collector levy and auction, CGS 12-155).

Most Connecticut towns that auction real estate for unpaid taxes use the same counsel
(Pullman & Comley), which posts every upcoming auction on cttaxsales.com: town, auction date
and one notice per property (delinquent taxpayer, total amount due). robots.txt allows the
pages with a 3-second crawl delay, which this reader keeps.

Each address is classed with the town assessor's state use code (CT statewide CAMA layer),
the same way as the court foreclosure list; only commercial, industrial and apartment
properties (or business-owned unmatched ones, for review) are kept.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime

from bs4 import BeautifulSoup

from .common import Http, centroid, geocode, money, norm_street, slim_geometry
from .ct import CAMA, CAMA_FIELDS, VILLAGE, CTParcels, _cama_props, classify

log = logging.getLogger(__name__)

UPCOMING = "https://cttaxsales.com/upcoming-tax-sales/"
UA = "NJ-Distress-Tracker/1.0 (+https://nickrogers280-coder.github.io/nj-distress-map/)"

_DATE = re.compile(r"(?:(\d{1,2}:\d\d\s*[ap]\.?m\.?)\s*on\s*)?([A-Z][a-z]+ \d{1,2}, \d{4})")


def _date(s: str) -> str | None:
    try:
        return datetime.strptime(s, "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def parse_upcoming(html: str) -> list[dict]:
    """-> [{municipality, sale_date, sale_time, sale_place, address, notice_url}] in page order."""
    soup = BeautifulSoup(html, "lxml")
    root = soup.find(id="main-content") or soup.body
    out: list[dict] = []
    cur: dict = {}
    for el in root.descendants:
        if isinstance(el, str):
            t = re.sub(r"\s+", " ", el).strip()
            m = re.match(r"MUNICIPALITY:\s*(.+)", t)
            if m:
                cur = {"municipality": m.group(1).strip()}
                continue
            if cur and "sale_date" not in cur and (m := re.search(r"AUCTION DATE:\s*(.*)", t)):
                d = _DATE.search(m.group(1))
                if d:
                    cur["sale_date"], cur["sale_time"] = _date(d.group(2)), (d.group(1) or "").strip()
                continue
            if cur and "sale_place" not in cur and (m := re.match(r"LOCATION:\s*(.+)", t)):
                cur["sale_place"] = m.group(1).strip()
        elif getattr(el, "name", None) == "a" and cur.get("sale_date"):
            href = el.get("href") or ""
            if re.search(r"/wp-content/uploads/.*\.pdf$", href, re.I):
                out.append({**cur, "address": re.sub(r"\s+", " ", el.get_text(" ")).strip(), "notice_url": href})
    return out


def split_tax_address(addr: str) -> tuple[str, str]:
    """'35 Grove Street a/k/a 35-37 Grove Street, Vernon CT' -> ('35 Grove Street', 'Vernon')."""
    a = re.sub(r"^(?:mobile home at)\s+", "", addr, flags=re.I)
    m = re.search(r",\s*([A-Za-z .'-]+?)\s+CT\.?\s*\d{0,5}\s*$", a)
    town = m.group(1).strip() if m else ""
    first = re.split(r",| and |\ba/k/a\b|\baka\b", a[:m.start()] if m else a, flags=re.I)[0].strip()
    first = re.sub(r"\s+(?:Unit|Apt\.?|#|Trailer)\s*[\w-]+$", "", first, flags=re.I)
    # "16 Beverly Road, Vernon and 5 Laurel Road, Bolton CT": the first lot's town comes right after it.
    m2 = re.match(r"[^,]+,\s*([A-Za-z .'-]+?)\s+and\b", a)
    if m2:
        town = m2.group(1).strip()
    return first, town


def parse_notice(text: str) -> dict:
    g = lambda pat: (m.group(1).strip() if (m := re.search(pat, text, re.I | re.S)) else "")
    amt = g(r"TOTAL AMOUNT DUE:\s*\$([\d,]+(?:\.\d\d)?)")
    return {"taxpayer": re.sub(r"\s+", " ", g(r"DELINQUENT TAXPAYER:\s*(.+?)\n")),
            "amount": money(amt) if amt else None,
            "amount_through": g(r"TOTAL AMOUNT DUE:\s*\$[\d,.]+\s*through\s*([A-Z][a-z]+ \d{1,2}, \d{4})"),
            "boundaries": re.sub(r"\s+", " ", g(r"PROPERTY BOUNDARIES:\s*(.+?)\n")),
            "levying": g(r"LEVYING MUNICIPALITY:\s*(.+?)\n")}


def _pdf_text(data: bytes) -> str:
    """pdftotext (poppler, installed on the runner), first two pages."""
    import subprocess
    import tempfile
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(data)
        f.flush()
        return subprocess.run(["pdftotext", "-l", "2", f.name, "-"], capture_output=True, text=True, timeout=60).stdout


def parcel_at(http: Http, lat: float, lon: float) -> tuple[dict | None, dict | None]:
    """The assessor parcel under a geocoded point (for addresses the CAMA street match misses)."""
    d = http.json(CAMA, params={"geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint", "inSR": "4326",
                                "spatialRel": "esriSpatialRelIntersects", "outFields": CAMA_FIELDS, "returnGeometry": "true",
                                "outSR": "4326", "f": "geojson"})
    f = (d.get("features") or [None])[0]
    return (f["properties"], f.get("geometry")) if f else (None, None)


def run(http: Http | None = None) -> dict:
    http = http or Http(delay=3.0)          # robots.txt: Crawl-delay 3
    http.s.headers["User-Agent"] = UA
    parcels = CTParcels(Http(delay=0.3))
    errors: dict[str, str] = {}
    rows = parse_upcoming(http.get(UPCOMING).text)   # a failed read raises: nothing open gets closed
    if not rows:
        raise RuntimeError("cttaxsales.com upcoming list parsed empty (page layout changed?)")
    log.info("CT tax sales: %d properties listed", len(rows))
    props = []
    for r in rows:
        if re.search(r"^mobile home|acres? (?:on|of)|^0 |^0\.\d", r["address"], re.I):
            continue                        # mobile homes and unnumbered land are not tracked
        street, town = split_tax_address(r["address"])
        town = VILLAGE.get(town.title(), town)
        try:
            cama, geom = parcels.lookup(street, town)
        except Exception as e:  # noqa: BLE001
            errors[r["address"][:60]] = str(e)[:200]
            continue
        pt = None
        if not cama:
            try:
                pt = geocode(parcels.http, street, town, "CT")
                if pt:
                    cama, geom = parcel_at(parcels.http, *pt)
            except Exception as e:  # noqa: BLE001
                errors[r["address"][:60]] = f"geocode: {str(e)[:150]}"
        cat, cls, reason = classify("", cama, "")
        if cat is None and cama:
            continue
        n: dict = {}
        try:
            n = parse_notice(_pdf_text(http.get(r["notice_url"]).content))
        except Exception as e:  # noqa: BLE001
            errors[r["address"][:60]] = f"notice: {str(e)[:150]}"
        if cat is None:
            cat, cls, reason = classify("", None, n.get("taxpayer", ""))
            if cat is None:
                continue
        code = str((cama or {}).get("State_Use") or "").split(".")[0]
        grp = cls if cls in ("Commercial", "Industrial", "Apartments") else ""
        p = {
            "property_id": f"cttax:{norm_street(street)}:{town.lower()}",
            "state": "CT", "category": cat, "category_reason": reason,
            "pa_group": grp, "prop_class": grp or None,
            "class_label": f"{code} {(cama or {}).get('State_Use_Description') or ''}".strip() if cama else None,
            "class_system": "Connecticut assessor use code (town CAMA via CT GIS Office)" if cama else "No assessor match",
            "county": "Town tax sales", "muni": town, "street": street, "city": town,
            "sale_date": r["sale_date"], "sale_time": r.get("sale_time"), "sale_place": r.get("sale_place"),
            "latest_status": "Scheduled", "status_history": [["Scheduled", r["sale_date"]]],
            "sale_kind": "Municipal tax sale (tax collector's levy)",
            "plaintiff": n.get("levying") or r["municipality"], "defendant": n.get("taxpayer"),
            "judgment": n.get("amount"), "amount_label": "Total amount due" + (f" through {n['amount_through']}" if n.get("amount_through") else ""),
            "land_desc": n.get("boundaries") or None, "notice_type": "Notice of levy and sale of real estate",
            "listing_address": r["address"], "detail_url": r["notice_url"], "list_url": UPCOMING,
            "attorney": "Pullman & Comley (tax sale counsel)", "attorney_phone": "203-330-2230",
            "source": "Connecticut municipal tax sales (cttaxsales.com)",
        }
        if cama:
            p.update({k: v for k, v in _cama_props(cama).items() if v not in (None, "")})
            p["muni"] = cama.get("Town_Name") or town
        c = centroid(geom) if geom else pt
        if c:
            p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel" if geom else "geocode"
        g = slim_geometry(geom) if geom else None
        if g:
            p["parcel_geom"] = g
        props.append({k: v for k, v in p.items() if v not in (None, "")})
    return {"properties": props, "seen": len(rows), "errors": errors}

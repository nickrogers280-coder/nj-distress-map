"""Pennsylvania Tax Claim Bureau sales (upset, judicial and repository sales under the Real Estate Tax Sale Law).

County Tax Claim Bureaus (every county but Philadelphia and Allegheny) sell tax-delinquent property:
the upset sale (mostly September), the judicial sale (free of liens, mostly spring) and the repository
of unsold parcels. Two public sources:

* Bid4Assets (NOT READ: its edge refuses non-browser clients with a 403; kept for use with permission):
  many bureaus auction online. Bid4Assets' public "County Tax Sales" page lists every live
  storefront; each storefront's auctions (PIN / map number, minimum bid, closing time) come from the
  same public JSON the storefront page loads. Parcels are classed with the county's own assessment
  class (PASDA county layers); counties without a published class are left out (counted in `seen`).
* Delaware County: the Tax Claim Bureau's upset sale list PDF (owner, location, building description,
  assessment, total due), filtered on the county's building description and DVRPC land use.

Repository lists were checked (Berks, Adams, Delaware): they are almost entirely unaddressed lots, so
they aren't read.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date, datetime

from .common import Http, centroid, geocode, slim_geometry
from .pa import pa_class_fields
from .pa_delco import dvrpc_group, dvrpc_use, parcel_at, pdf_text
from .pa_parcels import PAParcels, apply

log = logging.getLogger(__name__)

B4A = "https://www.bid4assets.com"
UA = "NJ-Distress-Tracker/1.0 (+https://nickrogers280-coder.github.io/nj-distress-map/)"
PA_COUNTIES = ("Adams Allegheny Armstrong Beaver Bedford Berks Blair Bradford Bucks Butler Cambria Cameron Carbon Centre "
               "Chester Clarion Clearfield Clinton Columbia Crawford Cumberland Dauphin Delaware Elk Erie Fayette Forest "
               "Franklin Fulton Greene Huntingdon Indiana Jefferson Juniata Lackawanna Lancaster Lawrence Lebanon Lehigh "
               "Luzerne Lycoming McKean Mercer Mifflin Monroe Montgomery Montour Northampton Northumberland Perry "
               "Philadelphia Pike Potter Schuylkill Snyder Somerset Sullivan Susquehanna Tioga Union Venango Warren "
               "Washington Wayne Westmoreland Wyoming York").split()


def sale_kind(title: str) -> str:
    t = title.lower()
    return ("Tax claim judicial sale" if "judicial" in t else "Tax claim repository sale" if "repositor" in t
            else "Tax claim upset sale")


def pa_tax_storefronts(html: str) -> list[str]:
    return sorted({s for s in re.findall(r"/storefront/([A-Za-z0-9]+)", html)
                   if re.match(rf"({'|'.join(PA_COUNTIES)})PA", s, re.I) and "sheriff" not in s.lower()})


def _b4a_items(http: Http, slug: str) -> tuple[str, str, list[dict]]:
    page = http.get(f"{B4A}/storefront/{slug}").text
    title = (re.search(r"<title>([^<]+)", page) or [None, slug])[1].replace("Bid4Assets:", "").strip()
    m = re.search(r"getauctiondisplay/(\d+)", page)
    if not m:
        return title, "", []
    sid = int(m.group(1))
    out = []
    for col in sorted(set(re.findall(r'"StorefrontCollectionId":(\d+)', page))):
        for page_no in range(1, 30):
            r = http.s.post(f"{B4A}/api/storefront/auctions/index?take=500&skip={(page_no - 1) * 500}&page={page_no}&pageSize=500",
                            data=json.dumps({"storefrontId": sid, "storefrontCollectionId": int(col)}),
                            headers={"Content-Type": "application/json"}, timeout=60)
            r.raise_for_status()
            rows = r.json().get("data") or []
            out += rows
            if len(rows) < 500:
                break
    return title, str(sid), out


def bid4assets(http: Http, parcels: PAParcels) -> tuple[list[dict], dict, int]:
    errors, props, seen = {}, [], 0
    now = datetime.now().isoformat()
    slugs = pa_tax_storefronts(http.get(f"{B4A}/county-tax-sales").text)
    log.info("PA tax claim: %d PA storefronts on Bid4Assets", len(slugs))
    for slug in slugs:
        county = re.match(rf"({'|'.join(PA_COUNTIES)})", slug, re.I).group(1).title().replace("Mckean", "McKean")
        try:
            title, sid, items = _b4a_items(http, slug)
        except Exception as e:  # noqa: BLE001
            errors[f"{county} tax sale"] = str(e)[:200]
            continue
        live = [i for i in items if (i.get("bidCloseTime") or "") >= now]
        seen += len(live)
        if not live:
            continue
        if not parcels.has_class(county):
            log.info("PA tax claim %s: %d parcels, but no county class online; skipped", county, len(live))
            continue
        kind = sale_kind(title)
        for it in live:
            apn = re.sub(r"^.*?(?:PIN|APN|Map ID|Parcel)\s*:?\s*", "", it.get("asset_title") or "", flags=re.I).strip()
            info, geom = parcels.lookup(county, "", apn)
            if not info or not info.get("group"):
                continue
            close = (it.get("bidCloseTime") or "")[:10]
            p = {
                "property_id": f"pa:taxclaim:{county}:{apn}", "state": "PA", "county": county, "category": "target",
                "category_reason": info["class_system"], "sale_date": close, "sale_kind": kind,
                "latest_status": "Scheduled", "status_history": [[f"{kind} on Bid4Assets", close]],
                "plaintiff": f"{county} County Tax Claim Bureau", "upset": it.get("minimumBid") or None,
                "parcel_id": apn, "auction_id": it.get("auctionID"),
                "detail_url": f"{B4A}/auction/index/{it.get('auctionID')}", "list_url": f"{B4A}/storefront/{slug}",
                "source": f"{county} County Tax Claim Bureau sale on Bid4Assets",
            }
            apply(p, info, geom)
            props.append({k: v for k, v in p.items() if v not in (None, "")})
    return props, errors, seen


# --------------------------------------------------------------------------- Delaware County
DELCO_UPSET = "https://www.delcopa.gov/treasurer/upsetsales"
_DESC_KEEP = re.compile(r"STORE|STR\b|OFFICE|OFF\b|COMM|IND|WHSE|WAREHOUSE|FACTORY|PLANT|SHOP|REST|BANK|HOTEL|MOTEL|"
                        r"GAS|SERV STA|AUTO|BAR\b|TAVERN|CHURCH|SCHOOL|\b([5-9]|\d\d) APTS|APT BLDG|BLDG", re.I)


def parse_delco_upset(text: str) -> list[dict]:
    out = []
    for r in re.split(r"\n(?=RECORD#)", text)[1:]:
        lines = r.split("\n")
        m = re.search(r"FOLIO-NBR\s+([\d-]+)\s+SALE DATE:\s*(\d\d)/(\d\d)/(\d\d)\s+(.+)", lines[0])
        if not m:
            continue
        due = re.search(r"TOTAL DUE:\s*([\d,]+(?:\.\d+)?)", r)
        ass = re.search(r"CURRENT ASSESSMENT\s+([\d,]+)", r)
        out.append({
            "folio": m.group(1), "sale_date": f"20{m.group(4)}-{m.group(2)}-{m.group(3)}", "muni": m.group(5).strip(),
            "owner": " ".join(x[:30].strip() for x in lines[1:3] if x[:30].strip()),
            "location": lines[1][30:62].strip() if len(lines) > 1 else "",
            "desc": re.sub(r"\s{2,}.*$", "", lines[2][30:].strip()) if len(lines) > 2 else "",
            "assessment": float(ass.group(1).replace(",", "")) if ass else None,
            "due": float(due.group(1).replace(",", "")) if due else None,
        })
    return out


def delco(http: Http) -> tuple[list[dict], dict, int]:
    page = http.get(DELCO_UPSET).text
    urls = sorted({u if u.startswith("http") else "https://www.delcopa.gov" + u
                   for u in re.findall(r'href="([^"]*UpsetSale[^"]*\.pdf)"', page, re.I)})
    errors, props, recs = {}, [], []
    for u in urls:
        try:
            recs += parse_delco_upset(pdf_text(http, u))
        except Exception as e:  # noqa: BLE001
            errors[f"Delaware upset list {u.rsplit('/', 1)[-1]}"] = str(e)[:200]
    today = date.today().isoformat()
    for e in recs:
        if e["sale_date"] < today or not _DESC_KEEP.search(e["desc"]) or re.search(r"CHURCH|SCHOOL", e["desc"]):
            continue
        p = {"property_id": f"pa:taxclaim:Delaware:{e['folio']}", "state": "PA", "county": "Delaware", "category": "possible",
             "category_reason": f"County building description: {e['desc'].title()}",
             **pa_class_fields("", None, e["desc"].title(), "Delaware County building description (tax claim list)"),
             "street": e["location"].title(), "muni": e["muni"].title(), "city": e["muni"].upper(), "sale_date": e["sale_date"],
             "sale_kind": "Tax claim upset sale", "latest_status": "Scheduled", "status_history": [["Tax claim upset sale", e["sale_date"]]],
             "plaintiff": "Delaware County Tax Claim Bureau", "defendant": e["owner"].title(), "owner": e["owner"].title(),
             "judgment": e["due"], "amount_label": "Taxes due", "parcel_id": e["folio"], "net_value": e["assessment"],
             "value_label": "Assessment (county)", "list_url": DELCO_UPSET, "source": "Delaware County Tax Claim Bureau upset sale list"}
        try:
            g = geocode(http, e["location"], e["muni"], "PA")
            if g:
                p["lat"], p["lon"], p["geo_source"] = round(g[0], 6), round(g[1], 6), "address"
                f = parcel_at(http, *g)
                if f:
                    c = centroid(f["geometry"])
                    if c:
                        p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
                    p["parcel_geom"] = slim_geometry(f["geometry"])
                lu = dvrpc_use(http, p["lat"], p["lon"])
                grp = dvrpc_group(*lu) if lu else None
                if grp in ("Commercial", "Industrial"):
                    p.update(pa_class_fields(grp, lu[0], e["desc"].title(), "DVRPC 2023 land use + county building description"))
                    p["category"] = "target"
        except Exception as ex:  # noqa: BLE001
            errors[f"Delaware {e['location'][:40]}"] = str(ex)[:200]
        props.append({k: v for k, v in p.items() if v not in (None, "")})
    return props, errors, len(recs)


def run() -> dict:
    http = Http(delay=1.0)
    http.s.headers["User-Agent"] = UA
    parcels = PAParcels(Http(delay=0.3))
    props, errors, seen = [], {}, 0
    # Bid4Assets (where many bureaus auction) refuses non-browser clients, so `bid4assets()` is not called;
    # it stays here for use if Bid4Assets grants access.
    try:
        got, errs, n = delco(http)
        props, seen = props + got, seen + n
        errors.update(errs)
    except Exception as e:  # noqa: BLE001
        errors["Delaware tax claim list"] = str(e)[:200]
    return {"properties": props, "seen": seen, "errors": errors}

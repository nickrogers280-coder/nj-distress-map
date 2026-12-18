"""Pennsylvania sheriff sales held on Bid4Assets.

Sixteen PA sheriffs auction foreclosed property on Bid4Assets. Each county storefront lists, per
sale date, every property with its sheriff #, court case, plaintiff, defendant, debt amount,
township, parcel # (when the sheriff gives it) and auction status (preview, postponed, stayed,
sold). The data sits in the page itself, so no login is needed.

Philadelphia and Montgomery are read from CivilView (with more detail), so they're skipped here.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import date

from .common import Http, first_party_entity, is_entity
from .pa import pa_class_fields, split_pa_address
from .pa_parcels import PAParcels, apply

log = logging.getLogger(__name__)

BASE = "https://www.bid4assets.com"
STOREFRONTS = {
    "Adams": "adamscountysheriffsales", "Armstrong": "armstrongpasheriffsales", "Beaver": "beavercountypasheriffsales",
    "Bedford": "BedfordPASheriffSales", "Bradford": "BradfordPASheriffSales", "Cameron": "CameronPASheriffSales",
    "Carbon": "CarbonPASheriffSales", "Chester": "chestercopasheriffsales", "Columbia": "ColumbiaPASheriffSales",
    "Elk": "elksheriffsales", "Franklin": "franklincountypasheriffsales", "Indiana": "IndianaCountyPASheriff",
    "Monroe": "monroecountysheriffsales", "Schuylkill": "SchuylkillSheriffSales",
}
# Plaintiffs that only ever foreclose on homes and condos.
RESIDENTIAL_PLAINTIFF = re.compile(r"homeowners|condominium|community association|\bHOA\b|civic association", re.I)


def _grid(html: str) -> list[dict]:
    i = html.find('"data":{"Data":')
    if i < 0:
        return []
    obj, _ = json.JSONDecoder().raw_decode(html[i + 7:])
    return obj.get("Data") or []


def sale_dates(html: str) -> list[str]:
    m = re.search(r'<select id="SelectedSaleDateId"[^>]*>(.*?)</select>', html, re.S)
    return re.findall(r'value="(\d{8})"', m.group(1)) if m else []


def listings(http: Http, slug: str) -> list[dict]:
    first = http.get(f"{BASE}/{slug}").text
    rows = _grid(first)
    seen = {r.get("SaleDateString") for r in rows}
    for d in sale_dates(first):
        if d in seen:
            continue
        rows += _grid(http.get(f"{BASE}/{slug}", params={"salesdate": d}).text)
        seen.add(d)
    return rows


def status_of(r: dict) -> str:
    if r.get("IsStayed"):
        return r.get("CustomStayedStatusLabel") or "Stayed"
    if r.get("IsPostponed"):
        return "Postponed"
    s = r.get("AuctionStatusString") or ""
    return {"Preview": "Scheduled", "Active": "Bidding open"}.get(s, s or "Scheduled")


def run(counties: dict[str, str] | None = None) -> dict:
    counties = counties or STOREFRONTS
    http = Http(delay=0.6)
    parcels = PAParcels(http)
    props, errors, seen = [], {}, 0
    today = date.today().isoformat()
    for county, slug in counties.items():
        try:
            rows = listings(http, slug)
        except Exception as e:  # noqa: BLE001
            errors[county] = str(e)[:200]
            continue
        seen += len(rows)
        log.info("PA %s (Bid4Assets): %d listings", county, len(rows))
        for r in rows:
            sale = (r.get("SaleDate") or "")[:10]
            if sale and sale < today and not r.get("IsPostponed"):
                continue
            if RESIDENTIAL_PLAINTIFF.search(r.get("Plaintiff") or ""):
                continue
            street, city, zip_ = split_pa_address((r.get("Address") or "").replace(",", " "))
            info, geom = parcels.lookup(county, street, r.get("Apn"))
            defendant = (r.get("Defendant") or "").strip()
            if info and parcels.has_class(county):
                if not info.get("group"):
                    continue          # the county classes it residential, farm, exempt or vacant
                cat = "target"
                reason = info["class_system"]
            elif first_party_entity(defendant):
                cat, reason = "possible", ("No county property class online; owner is a business entity"
                                           if not info else "Parcel found but the county publishes no class; owner is a business entity")
            else:
                continue
            sid = r.get("SheriffNumber") or r.get("CourtCase") or str(r.get("AuctionID"))
            p = {
                "property_id": f"pa:b4a:{county}:{sid}", "state": "PA", "category": cat, "category_reason": reason,
                **pa_class_fields("", None, None, ""),
                "county": county, "muni": (r.get("Township") or "").title() or city.title() or county,
                "street": street, "city": city, "zip": zip_, "sale_date": sale or None,
                "sheriff_number": sid, "court_case": (r.get("CourtCase") or "").strip() or None,
                "plaintiff": (r.get("Plaintiff") or "").strip() or None, "defendant": defendant or None,
                "judgment": r.get("DebtAmount") or None, "attorney": (r.get("Attorney") or "").strip() or None,
                "latest_status": status_of(r), "status_history": [[status_of(r), sale or None]],
                "parcel_id": None if re.search(r"unknown", r.get("Apn") or "", re.I) else (r.get("Apn") or None),
                "detail_url": f"{BASE}/auction/{r.get('AuctionID')}", "list_url": f"{BASE}/{slug}",
                "source": f"{county} County Sheriff sale on Bid4Assets", "auction_id": r.get("AuctionID"),
            }
            if r.get("MinimumBid") and r["MinimumBid"] > 1:
                p["upset"] = r["MinimumBid"]
            apply(p, info, geom)
            props.append({k: v for k, v in p.items() if v not in ("",)})
    return {"properties": props, "seen": seen, "errors": errors}

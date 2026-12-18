"""Pennsylvania pre-foreclosure: foreclosure cases filed in the county Court of Common Pleas.

PA has no separate lis pendens filing for most foreclosures. The lender files a Complaint in
Mortgage Foreclosure (or, on many commercial loans, confesses judgment on the note), and the
Prothonotary / Department of Court Records docket is the public notice. We watch those dockets
county by county and keep the cases that hit commercial, industrial or 5+ unit apartment parcels.

Allegheny: the county publishes every foreclosure filing (case #, parcel #, plaintiff, amount,
last docket activity) as open data on the Western PA Regional Data Center, refreshed weekly, and
its full assessment roll (class, use, value, owner mailing address) the same way.
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from .common import Http, arcgis_query, centroid, slim_geometry
from .pa import pa_class_fields
from .pa_delco import dvrpc_group, dvrpc_use

log = logging.getLogger(__name__)

WPRDC_SQL = "https://data.wprdc.org/api/3/action/datastore_search_sql"
ALLEGHENY_FILINGS = "859bccfd-0e12-4161-a348-313d734f25fd"
ALLEGHENY_ASSESS = "65855e14-549e-4992-b5be-d629afc676fa"
ALLEGHENY_PARCELS = "https://gisdata.alleghenycounty.us/arcgis/rest/services/OPENDATA/Parcels/MapServer/0/query"
ALLEGHENY_DOCKETS = "https://dcr.alleghenycounty.us/"
ALLEGHENY_PARCEL_PAGE = "https://www2.alleghenycounty.us/RealEstate/GeneralInfo?ParcelID="

ASSESS_FIELDS = ['PARID', 'PROPERTYHOUSENUM', 'PROPERTYFRACTION', 'PROPERTYADDRESS', 'PROPERTYCITY', 'PROPERTYZIP',
                 'PROPERTYUNIT', 'MUNIDESC', 'OWNERDESC', 'CLASSDESC', 'USECODE', 'USEDESC', 'LOTAREA', 'SALEDATE',
                 'SALEPRICE', 'SALEDESC', 'CHANGENOTICEADDRESS1', 'CHANGENOTICEADDRESS2', 'CHANGENOTICEADDRESS3',
                 'CHANGENOTICEADDRESS4', 'FAIRMARKETBUILDING', 'FAIRMARKETLAND', 'FAIRMARKETTOTAL', 'STORIES',
                 'YEARBLT', 'FINISHEDLIVINGAREA', 'TAXDESC']


def _sql(http: Http, sql: str) -> list[dict]:
    for attempt in range(3):
        try:
            r = http.s.post(WPRDC_SQL, json={"sql": sql}, timeout=180)
            r.raise_for_status()
            d = r.json()
            if d.get("success"):
                return d["result"]["records"]
            raise RuntimeError(str(d.get("error"))[:300])
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                raise
            log.warning("WPRDC query failed (%s); retrying", e)
    return []


def allegheny_group(a: dict) -> str | None:
    """Allegheny class/use -> PA filter group, or None for what we don't track."""
    cls = (a.get("CLASSDESC") or "").upper()
    use = (a.get("USEDESC") or "").upper()
    if "VACANT" in use or "LAND" == use.strip() or re.search(r"\bLOT\b|PARKING LOT ONLY", use) and "GARAGE" not in use:
        return None
    # "APART: 5-19 UNITS" is an apartment building; "RETL/APT'S OVER" / "OFFICE/APARTMENTS OVER" is mixed use (commercial).
    if re.match(r"APART", use) and not re.search(r"\b(2|3|4)\b.*UNIT", use):
        return "Apartments" if cls in ("COMMERCIAL", "RESIDENTIAL") else None
    if cls == "INDUSTRIAL":
        return "Industrial"
    if cls == "COMMERCIAL":
        return "Commercial"
    return None


def case_type(case_id: str) -> str:
    p = (case_id or "")[:2].upper()
    return {"MG": "Mortgage foreclosure (MG docket)", "GD": "General docket (GD) — often commercial foreclosures and confessed judgments",
            "LT": "Landlord-tenant"}.get(p, p)


def allegheny(http: Http | None = None, since_days: int = 730) -> dict:
    http = http or Http(delay=0.2, timeout=120)
    since = (date.today() - timedelta(days=since_days)).isoformat()
    filings = _sql(http, f'SELECT pin, block_lot, filing_date, case_id, municipality, amount, plaintiff, last_activity '
                         f'FROM "{ALLEGHENY_FILINGS}" WHERE filing_date >= \'{since}\'')
    log.info("PA Allegheny: %d foreclosure filings since %s", len(filings), since)
    pins = sorted({f["pin"] for f in filings if f.get("pin")})
    parcels: dict[str, dict] = {}
    cols = ", ".join(f'"{c}"' for c in ASSESS_FIELDS)
    for i in range(0, len(pins), 300):
        chunk = ",".join("'" + p.replace("'", "") + "'" for p in pins[i:i + 300])
        for a in _sql(http, f'SELECT {cols} FROM "{ALLEGHENY_ASSESS}" WHERE "PARID" IN ({chunk})'):
            parcels[a["PARID"]] = a
    props, errors = [], {}
    # One property per parcel: the most recent case on it leads, the others are listed with it.
    by_pin: dict[str, list[dict]] = {}
    for f in filings:
        by_pin.setdefault(f["pin"], []).append(f)
    for pin, cases in by_pin.items():
        a = parcels.get(pin)
        if not a:
            continue
        grp = allegheny_group(a)
        if not grp:
            continue
        cases.sort(key=lambda c: (c.get("filing_date") or "", c.get("case_id") or ""), reverse=True)
        c = cases[0]
        street = " ".join(x for x in [str(a.get("PROPERTYHOUSENUM") or "").strip(), (a.get("PROPERTYFRACTION") or "").strip(),
                                      (a.get("PROPERTYADDRESS") or "").strip()] if x and x != "0").title()
        mailing = ", ".join(x.strip() for x in [a.get("CHANGENOTICEADDRESS1"), a.get("CHANGENOTICEADDRESS2"),
                                                 a.get("CHANGENOTICEADDRESS3"), a.get("CHANGENOTICEADDRESS4")] if x and x.strip())
        amt = c.get("amount") or None
        p = {
            "property_id": f"pa:pre:allegheny:{pin}", "state": "PA", "stage": "pre", "category": "target",
            "category_reason": f"Allegheny County class {a.get('CLASSDESC', '').title()} · {a.get('USEDESC', '').title()}",
            **pa_class_fields(grp, a.get("CLASSDESC"), a.get("USEDESC"), "Allegheny County assessment class / use code"),
            "county": "Allegheny", "muni": re.sub(r"^\d+\w*\s+Ward\s*-\s*", "", (a.get("MUNIDESC") or c.get("municipality") or "").strip()).title(),
            "street": street, "city": (a.get("PROPERTYCITY") or "").strip(), "zip": (a.get("PROPERTYZIP") or "").strip(),
            "lp_status": "pending", "recorded": c.get("filing_date"), "complaint_filed": c.get("filing_date"),
            "docket": c.get("case_id"), "court_case": c.get("case_id"), "case_kind": case_type(c.get("case_id")),
            "last_activity": c.get("last_activity"), "plaintiff": c.get("plaintiff"),
            "mortgage_amount": amt, "amount_label": "Amount claimed",
            "other_cases": [{"case": x.get("case_id"), "filed": x.get("filing_date"), "plaintiff": x.get("plaintiff"),
                             "amount": x.get("amount") or None} for x in cases[1:]],
            "owner_type": (a.get("OWNERDESC") or "").title() or None, "owner_mailing": mailing.title() or None,
            "net_value": a.get("FAIRMARKETTOTAL"), "value_label": "Fair market value (county)",
            "land_val": a.get("FAIRMARKETLAND"), "imprvt_val": a.get("FAIRMARKETBUILDING"),
            "calc_acre": round(a["LOTAREA"] / 43560, 3) if a.get("LOTAREA") else None,
            "yr_constr": a.get("YEARBLT") or None,
            "bldg_desc": " · ".join(x for x in [(a.get("USEDESC") or "").title(),
                                                f"{a['STORIES']} stories" if a.get("STORIES") else "",
                                                f"{int(a['FINISHEDLIVINGAREA']):,} SF" if a.get("FINISHEDLIVINGAREA") else ""] if x),
            "last_sale_price": a.get("SALEPRICE") if (a.get("SALEPRICE") or 0) > 1 else None,
            "last_sale_date": _mdY(a.get("SALEDATE")), "parcel_id": pin, "parcel_url": ALLEGHENY_PARCEL_PAGE + pin,
            "detail_url": ALLEGHENY_DOCKETS, "source": "Allegheny County Dept. of Court Records foreclosure filings (WPRDC open data)",
            "status_history": [[f"Foreclosure filed ({c.get('case_id')})", c.get("filing_date")]] +
                              ([["Last docket activity", c.get("last_activity")]] if c.get("last_activity") and c.get("last_activity") != c.get("filing_date") else []),
            "latest_status": "Foreclosure filed",
        }
        props.append(p)
    _outlines(http, props, errors)
    return {"properties": props, "seen": len(filings), "errors": errors}


def _mdY(s):
    m = re.match(r"(\d{2})-(\d{2})-(\d{4})", s or "")
    return f"{m.group(3)}-{m.group(1)}-{m.group(2)}" if m else None


def _outlines(http: Http, props: list[dict], errors: dict) -> None:
    by = {p["parcel_id"]: p for p in props}
    ids = list(by)
    for i in range(0, len(ids), 80):
        chunk = ",".join(f"'{x}'" for x in ids[i:i + 80])
        try:
            feats = arcgis_query(http, ALLEGHENY_PARCELS, f"PIN IN ({chunk})", "PIN", geometry=True, n=200)
        except Exception as e:  # noqa: BLE001
            errors["Allegheny parcel outlines"] = str(e)[:200]
            continue
        for f in feats:
            p = by.get(f["properties"].get("PIN"))
            if not p:
                continue
            c = centroid(f.get("geometry"))
            if c:
                p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
            g = slim_geometry(f.get("geometry"))
            if g:
                p["parcel_geom"] = g


BUCKS = "https://propublic.buckscountyonline.org/PSI"
# Bucks case types: complaint in mortgage foreclosure; confessions of judgment that reach real estate.
# (Confessions of judgment for money or possession are mostly landlords v. tenants, so they're left out.)
BUCKS_TYPES = {"1080": "Complaint in mortgage foreclosure", "1099": "Confession of judgment in mortgage foreclosure"}


def _bucks_search(http: Http, case_type: str, since: date) -> list[dict]:
    from html import unescape
    out, skip = [], 0
    while True:
        params = {"CaseType": case_type, "DateCommencedFrom": since.strftime("%m/%d/%Y"),
                  "DateCommencedTo": date.today().strftime("%m/%d/%Y"), "Court": "C", "fromAdv": "1", "Count": "50", "Q": ""}
        if skip:
            params["Skip"] = str(skip)
        resp = http.get(BUCKS + "/v/search/case", params=params)
        if "/auth" in resp.url or "Login" in resp.text[:3000] and "Case_" not in resp.text:
            raise RuntimeError("Bucks docket search now requires a login (not used)")
        h = resp.text
        items = re.findall(r"<a id='Case_(\d+)' href='([^']+)'>\s*<b>([^<]+)</b>\s*([^<]*)</a><br />\s*([^<]*?)\s*<br />\s*"
                           r"<span>Commenced: ([^<]+)</span>", h)
        for cid, href, num, remarks, caption, commenced in items:
            out.append({"id": cid, "href": href, "case": num.strip(), "remarks": unescape(" ".join(remarks.split())),
                        "caption": unescape(" ".join(caption.split())), "commenced": commenced.strip()})
        total = re.search(r"of\s*</span>\s*<span>(\d+) Results", h)
        skip += 50
        if not items or not total or skip >= int(total.group(1)) or skip > 2000:
            return out


def _bucks_case(http: Http, href: str) -> dict:
    h = http.get("https://propublic.buckscountyonline.org" + href).text
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", h, flags=re.S)
    t = re.sub(r"\s*\|[\s|]*", "|", re.sub(r"<[^>]+>", "|", t))
    def field(label):
        m = re.search(r"\|" + re.escape(label) + r"\|([^|]*)\|", t)
        return m.group(1).strip() if m else ""
    return {"plaintiff": field("Caption Plaintiff"), "defendant": field("Caption Defendant"), "parcel": field("Parcel Number"),
            "judge": field("Judge"), "last_filing": field("Last Filing Date"), "lis_pendens": field("Lis Pendens Indicator")}


def bucks(http: Http | None = None, since_days: int = 365) -> dict:
    from datetime import datetime
    from .pa_parcels import PAParcels, apply
    http = http or Http(delay=0.5)
    parcels = PAParcels(http)
    since = date.today() - timedelta(days=since_days)
    props, errors, seen = [], {}, 0
    for ct, label in BUCKS_TYPES.items():
        try:
            rows = _bucks_search(http, ct, since)
        except Exception as e:  # noqa: BLE001
            errors[f"Bucks {label}"] = str(e)[:200]
            continue
        seen += len(rows)
        for r in rows:
            if ct == "1080" and "COMMERCIAL" not in r["remarks"].upper():
                continue               # the court tags each mortgage foreclosure RESIDENTIAL or COMMERCIAL
            try:
                d = _bucks_case(http, r["href"])
            except Exception as e:  # noqa: BLE001
                errors[r["case"]] = str(e)[:200]
                continue
            if not d["parcel"]:
                continue               # a money judgment with no real estate named
            info, geom = parcels.lookup("Bucks", "", d["parcel"])
            filed = datetime.strptime(r["commenced"], "%m/%d/%Y").date().isoformat()
            last = None
            try:
                last = datetime.strptime(d["last_filing"], "%m/%d/%Y").date().isoformat()
            except ValueError:
                pass
            p = {
                "property_id": f"pa:pre:bucks:{d['parcel']}", "state": "PA", "stage": "pre", "category": "target",
                "category_reason": "Court classifies the case as commercial" if ct == "1080" else label,
                **pa_class_fields("Commercial", "Commercial", "Court case type: " + label.lower(), "Bucks County Court of Common Pleas case type"),
                "county": "Bucks", "lp_status": "pending", "recorded": filed, "complaint_filed": filed,
                "docket": r["case"], "court_case": r["case"], "case_kind": r["remarks"].title(), "last_activity": last,
                "plaintiff": d["plaintiff"] or r["caption"].split(" vs. ")[0], "defendant": d["defendant"],
                "parcel_id": d["parcel"], "detail_url": "https://propublic.buckscountyonline.org" + r["href"],
                "source": "Bucks County Prothonotary (court docket)", "latest_status": "Foreclosure filed",
                "status_history": [[f"{label} ({r['case']})", filed]] + ([["Last docket activity", last]] if last and last != filed else []),
            }
            if info:
                apply(p, info, geom)
                p.update(pa_class_fields("Commercial", "Commercial", "Court case type: " + label.lower(),
                                         "Bucks County Court of Common Pleas case type"))
            # The court's COMMERCIAL tag describes the loan, not the building (plenty are houses with a business
            # loan). Bucks publishes no property class, so check DVRPC's 2023 parcel land use at the lot.
            if p.get("lat") is not None:
                try:
                    lu = dvrpc_use(http, p["lat"], p["lon"])
                except Exception:  # noqa: BLE001
                    lu = None
                if lu:
                    grp = dvrpc_group(*lu)
                    if grp is None:
                        continue
                    if grp == "Apartments":
                        p.update(pa_class_fields("", lu[0], lu[1], "DVRPC 2023 land use (Bucks publishes no class)"))
                        p["category"] = "possible"
                    else:
                        p.update(pa_class_fields(grp, lu[0], lu[1], "DVRPC 2023 land use (Bucks publishes no class)"))
                    p["category_reason"] = f"Court case tagged commercial; DVRPC 2023 land use: {lu[1]}"
            props.append(p)
    return {"properties": props, "seen": seen, "errors": errors}


def run() -> dict:
    out = {"properties": [], "seen": 0, "errors": {}}
    for name, fn in (("Allegheny", allegheny), ("Bucks", bucks)):
        try:
            r = fn()
        except Exception as e:  # noqa: BLE001
            out["errors"][name] = str(e)[:300]
            continue
        out["properties"] += r["properties"]
        out["seen"] += r["seen"]
        out["errors"].update(r["errors"])
    return out

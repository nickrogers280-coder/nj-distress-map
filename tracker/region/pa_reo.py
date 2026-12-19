"""Pennsylvania bank-owned (REO) commercial properties, from recorded sheriff deeds.

When nobody outbids the foreclosing lender at a PA sheriff sale, the sheriff deeds the property to
the lender (or its trust / servicer). Those deeds are public:

* Philadelphia: the Dept. of Records' real estate transfer data (OpenDataPhilly, `rtt_summary`)
  names grantor and grantee on every SHERIFF'S DEED. Joined to OPA for the city's own category.
* Allegheny: the county's property sales data (WPRDC) marks SHERIFF DEED transfers. Buyer names
  aren't published, so the buyer is read from the new owner's tax-bill mailing address plus the
  plaintiff on the parcel's foreclosure case (county court records, WPRDC).

Each deed becomes a pin with stage "reo_hist" (lender took title) or "sale_hist" (an outside bidder
bought it). Only properties in the county's commercial / industrial / 5+ apartment classes are kept.
"""
from __future__ import annotations

import logging
import re
from datetime import date, timedelta

from .common import Http, centroid, slim_geometry
from .pa import OPA, OPA_GROUP, OPA_PAGE, OPA_SQL, _opa_props, pa_class_fields
from .pa_courts import (ALLEGHENY_ASSESS, ALLEGHENY_FILINGS, ALLEGHENY_PARCEL_PAGE, ASSESS_FIELDS, _mdY, _outlines,
                        _sql, allegheny_group)

log = logging.getLogger(__name__)

ALLEGHENY_SALES = "5bbe6c55-bce6-4edb-9d04-68edeb6bf7b1"

LENDER = re.compile(
    r"\bBANK\b|\bBANCORP|\bTRUST\b|\bTR\b|\bFSB\b|SAVINGS|\bREO\b|MORTGAGE|LENDING|\bLOANS?\b|SERVICING|CREDIT UNION|"
    r"FINANCIAL|\bFUNDING\b|\bNOTE\b|\bSPV\b|CAPITAL\b|TAX LIEN|SHARESTATES|\bFNMA\b|FANNIE|FREDDIE|FEDERAL HOME|"
    r"\bHUD\b|SECRETARY OF HOUSING|\bN\.?A\.?$|NATIONAL ASSOCIATION|\b\d{4}-[A-Z]{1,3}\d{1,3}\b|CERTIFICATEHOLDERS|"
    r"ACQUISITION|ASSET[S]? (?:TRUST|LLC|HOLDINGS)", re.I)
# Tax-bill mailing addresses of national servicers / special servicers (new owner = lender).
SERVICER_ADDR = [
    (r"2340\s+COLLINS AVE.*(?:STE|SUITE)\s*700", "Rialto (CMBS special servicer), Miami"),
    (r"8950\s+CYPRESS WATERS", "Mr. Cooper / Nationstar, Coppell TX"),
    (r"3501\s+OLYMPUS BLVD", "Lender's servicer, Coppell TX"),
    (r"60\s+LIVINGSTON AVE.*(?:EP-MN|SAINT PAUL|ST PAUL)", "U.S. Bank, St. Paul"),
    (r"1661\s+WORTHINGTON RD", "Ocwen / PHH (servicer), West Palm Beach"),
    (r"3144\s+S?\s*WINTON RD", "MMG REO / lender's asset manager, Rochester NY"),
    (r"1600\s+S(?:OUTH)?\s+DOUGLASS RD", "Rushmore (servicer), Anaheim"),
    (r"14841\s+DALLAS PKWY", "Ocwen / Shellpoint asset mgmt, Dallas"),
    (r"75\s+BEATTIE PL", "Shellpoint (servicer), Greenville SC"),
    (r"4000\s+CHEMICAL RD", "Lender's servicer, Plymouth Meeting"),
]


def servicer_at(mailing: str) -> str | None:
    m = re.sub(r"\s+", " ", (mailing or "").upper())
    for pat, name in SERVICER_ADDR:
        if re.search(pat, m):
            return name
    return None


def _same_party(a: str, b: str) -> bool:
    w = lambda s: {x for x in re.findall(r"[A-Z0-9]{3,}", (s or "").upper()) if x not in {"LLC", "INC", "THE", "TRUST", "BANK", "NATIONAL", "ASSOCIATION", "AS", "TRUSTEE"}}
    a, b = w(a), w(b)
    return bool(a and b and len(a & b) >= min(2, len(a), len(b)))


# --------------------------------------------------------------------------- Philadelphia

def philadelphia(http: Http, since_days: int = 365) -> tuple[list[dict], dict]:
    codes = ",".join(f"'{c}'" for c in OPA_GROUP)
    q = f"""SELECT r.document_id, r.recording_date::date rec, r.document_date::date doc, r.grantors, r.grantees,
            r.total_consideration, r.opa_account_num acct
            FROM rtt_summary r JOIN opa_properties_public o ON o.parcel_number = r.opa_account_num
            WHERE r.document_type = 'SHERIFF''S DEED' AND r.recording_date > now() - interval '{int(since_days)} days'
            AND o.category_code IN ({codes}) ORDER BY r.recording_date DESC"""
    deeds = http.json(OPA_SQL, params={"q": q}).get("rows", [])
    log.info("PA Philadelphia: %d commercial sheriff deeds in %d days", len(deeds), since_days)
    opa = OPA(http).lookup([d["acct"] for d in deeds])
    shapes = OPA(http).outlines([d["acct"] for d in deeds])
    props, seen_acct = [], set()
    for d in deeds:
        acct, o = d["acct"], opa.get(d["acct"])
        if not o or acct in seen_acct:
            continue
        seen_acct.add(acct)
        grp = OPA_GROUP.get(str(o.get("category_code")))
        desc = (o.get("building_code_description") or o.get("category_code_description") or "").strip()
        if not grp or re.search(r"WORSHIP|CHURCH|VACANT|PARKING LOT", desc, re.I):
            continue
        grantee, grantor = (d.get("grantees") or "").strip(), (d.get("grantors") or "").strip()
        owner_now = " / ".join(x for x in [o.get("owner_1"), o.get("owner_2")] if x)
        rec = str(d.get("rec") or "")[:10]
        lender = bool(LENDER.search(grantee)) and not re.search(r"CITY OF PHILADELPHIA|LAND BANK|REDEVELOPMENT", grantee, re.I)
        resold = owner_now and not _same_party(owner_now, grantee) and not _same_party(owner_now, grantor)
        osd = str(o.get("sale_date") or "")[:10]
        p = {
            "property_id": f"pa:deed:philadelphia:{acct}", "state": "PA", "category": "target",
            "stage": "reo_hist" if lender else "sale_hist", "outcome": "reo" if lender else "sold",
            "outcome_date": rec, "reo_kind": "sheriff's sale", "reo_price": d.get("total_consideration"),
            "sold_price": d.get("total_consideration"),
            "resale_date": osd if lender and resold and osd > rec else None,
            "resale_price": o.get("sale_price") if lender and resold and osd > rec else None,
            "category_reason": f"OPA category {o['category_code']} ({desc.title()})",
            **pa_class_fields(grp, o.get("category_code_description"), desc, "Philadelphia OPA category"),
            "county": "Philadelphia", "muni": "Philadelphia", "street": (o.get("location") or "").title(), "city": "Philadelphia",
            "plaintiff": grantee, "defendant": grantor, "buyer": grantee,
            "hist_note": "Source: Philadelphia Dept. of Records deed data (OpenDataPhilly real estate transfers): "
                         "grantor, grantee and price on the recorded sheriff's deed.",
            "parcel_id": acct, "parcel_url": OPA_PAGE + acct, "detail_url": OPA_PAGE + acct,
            "source": "Philadelphia recorded sheriff's deeds (OpenDataPhilly)",
            "status_history": [["Sheriff's deed recorded" + (f" to {grantee.title()}" if grantee else ""), rec]],
            "latest_status": "Bank-owned (REO)" if lender else "Sold at sheriff sale",
        }
        p.update({k: v for k, v in _opa_props(o).items() if v not in (None, "")})
        if o.get("lat"):
            p["lat"], p["lon"], p["geo_source"] = round(o["lat"], 6), round(o["lon"], 6), "parcel"
        g = slim_geometry(shapes.get(acct))
        if g:
            p["parcel_geom"] = g
        props.append({k: v for k, v in p.items() if v not in (None, "")})
    return props, {}


# --------------------------------------------------------------------------- Allegheny

def allegheny(http: Http, since_days: int = 365) -> tuple[list[dict], dict]:
    since = (date.today() - timedelta(days=since_days)).isoformat()
    deeds = _sql(http, f'SELECT "PARID", "SALEDATE", "RECORDDATE", "PRICE" FROM "{ALLEGHENY_SALES}" '
                       f'WHERE "INSTRTYPDESC" = \'SHERIFF DEED\' AND "SALEDATE" >= \'{since}\'')
    pins = sorted({d["PARID"] for d in deeds})
    log.info("PA Allegheny: %d sheriff deeds (%d parcels) since %s", len(deeds), len(pins), since)
    cols = ", ".join(f'"{c}"' for c in ASSESS_FIELDS)
    parcels: dict[str, dict] = {}
    for i in range(0, len(pins), 300):
        chunk = ",".join("'" + p.replace("'", "") + "'" for p in pins[i:i + 300])
        for a in _sql(http, f'SELECT {cols} FROM "{ALLEGHENY_ASSESS}" WHERE "PARID" IN ({chunk}) '
                            f'AND "CLASSDESC" IN (\'COMMERCIAL\', \'INDUSTRIAL\', \'RESIDENTIAL\')'):
            if allegheny_group(a):
                parcels[a["PARID"]] = a
    cases: dict[str, list[dict]] = {}
    keep = sorted(parcels)
    for i in range(0, len(keep), 300):
        chunk = ",".join("'" + p + "'" for p in keep[i:i + 300])
        for f in _sql(http, f'SELECT pin, filing_date, case_id, amount, plaintiff FROM "{ALLEGHENY_FILINGS}" WHERE pin IN ({chunk})'):
            cases.setdefault(f["pin"], []).append(f)
    props, done = [], set()
    for d in sorted(deeds, key=lambda d: d.get("SALEDATE") or "", reverse=True):
        pin, a = d["PARID"], parcels.get(d["PARID"])
        if not a or pin in done:
            continue
        done.add(pin)
        grp = allegheny_group(a)
        sold = str(d.get("SALEDATE") or "")[:10]
        before = [c for c in cases.get(pin, []) if (c.get("filing_date") or "") <= sold]
        before.sort(key=lambda c: c.get("filing_date") or "", reverse=True)
        case = before[0] if before else None
        plaintiff = (case or {}).get("plaintiff") or ""
        mailing = ", ".join(x.strip() for x in [a.get("CHANGENOTICEADDRESS1"), a.get("CHANGENOTICEADDRESS2"),
                                                 a.get("CHANGENOTICEADDRESS3"), a.get("CHANGENOTICEADDRESS4")] if x and x.strip())
        mailing = re.sub(r"\s+", " ", mailing)
        servicer = servicer_at(mailing)
        out_of_state = bool(re.search(r"\b(?!PA\b)[A-Z]{2}\s*(?:\d{5})?\s*$", mailing.upper().rstrip(", ")))
        lender = bool(servicer) or (bool(LENDER.search(plaintiff)) and out_of_state)
        later = _mdY(a.get("SALEDATE"))
        resold = lender and later and later > sold and "SHERIFF" not in (a.get("SALEDESC") or "").upper()
        street = " ".join(x for x in [str(a.get("PROPERTYHOUSENUM") or "").strip(), (a.get("PROPERTYFRACTION") or "").strip(),
                                      (a.get("PROPERTYADDRESS") or "").strip()] if x and x != "0").title()
        why = (f"new owner's tax bills go to {servicer}" if servicer else
               f"foreclosing plaintiff {plaintiff.title()}; tax bills now go out of state" if lender else
               "buyer not named in county data; tax bills go to " + (mailing.title() or "?"))
        p = {
            "property_id": f"pa:deed:allegheny:{pin}", "state": "PA", "category": "target",
            "stage": "reo_hist" if lender else "sale_hist", "outcome": "reo" if lender else "sold",
            "outcome_date": sold, "reo_kind": "sheriff's sale", "reo_price": d.get("PRICE"), "sold_price": d.get("PRICE"),
            "resale_date": later if resold else None, "resale_price": a.get("SALEPRICE") if resold else None,
            "category_reason": f"Allegheny County class {(a.get('CLASSDESC') or '').title()} · {(a.get('USEDESC') or '').title()}",
            **pa_class_fields(grp, a.get("CLASSDESC"), a.get("USEDESC"), "Allegheny County assessment class / use code"),
            "county": "Allegheny", "muni": re.sub(r"^\d+\w*\s+Ward\s*-\s*", "", (a.get("MUNIDESC") or "").strip()).title(),
            "street": street, "city": (a.get("PROPERTYCITY") or "").strip().title(), "zip": (a.get("PROPERTYZIP") or "").strip(),
            "plaintiff": plaintiff or None, "court_case": (case or {}).get("case_id"), "docket": (case or {}).get("case_id"),
            "judgment": (case or {}).get("amount") or None, "amount_label": "Amount claimed in foreclosure",
            "buyer_mailing": mailing.title() or None, "owner_mailing": mailing.title() or None, "buyer_basis": why,
            "owner_type": (a.get("OWNERDESC") or "").title() or None,
            "net_value": a.get("FAIRMARKETTOTAL"), "value_label": "Fair market value (county)",
            "land_val": a.get("FAIRMARKETLAND"), "imprvt_val": a.get("FAIRMARKETBUILDING"),
            "calc_acre": round(a["LOTAREA"] / 43560, 3) if a.get("LOTAREA") else None, "yr_constr": a.get("YEARBLT") or None,
            "bldg_desc": " · ".join(x for x in [(a.get("USEDESC") or "").title(), f"{a['STORIES']} stories" if a.get("STORIES") else "",
                                                f"{int(a['FINISHEDLIVINGAREA']):,} SF" if a.get("FINISHEDLIVINGAREA") else ""] if x),
            "hist_note": "Source: Allegheny County property sales (sheriff deed) and assessment data on WPRDC; the foreclosing "
                         "plaintiff is from the county's court records. The county doesn't publish buyer names: " + why + ".",
            "parcel_id": pin, "parcel_url": ALLEGHENY_PARCEL_PAGE + pin, "detail_url": ALLEGHENY_PARCEL_PAGE + pin,
            "source": "Allegheny County sheriff deeds (WPRDC open data)",
            "status_history": ([[f"Foreclosure filed ({case.get('case_id')})", case.get("filing_date")]] if case else []) +
                              [["Sheriff's deed" + (" to the lender" if lender else ""), sold]],
            "latest_status": "Bank-owned (REO)" if lender else "Sold at sheriff sale",
        }
        props.append({k: v for k, v in p.items() if v not in (None, "")})
    errors: dict = {}
    _outlines(http, props, errors)
    return props, errors


def run() -> dict:
    http = Http(delay=0.2, timeout=120)
    props, errors = [], {}
    for name, fn in (("Philadelphia", philadelphia), ("Allegheny", allegheny)):
        try:
            got, errs = fn(http)
            props += got
            errors.update(errs)
        except Exception as e:  # noqa: BLE001
            errors[name] = f"sheriff deeds: {str(e)[:200]}"
    return {"properties": props, "seen": len(props), "errors": errors}

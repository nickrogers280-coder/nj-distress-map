"""New York counties' own delinquent-tax / in-rem tax foreclosure lists (outside NYC).

New York counties foreclose unpaid property taxes themselves ("in rem", RPTL Article 11). Several publish the
parcels they're pursuing. Commercial, industrial and apartment parcels (NYS class 400s, 700s) are kept;
houses, vacant land and churches are not.

Albany County: the Division of Finance publishes its delinquent parcels as a public ArcGIS layer (the
"Delinquent Tax Parcels Interactive Map"), with the NYS property class, owner, assessment and the lot outline.
Its two PDF lists mark the parcels already in the county's foreclosure case ("Countywide Liens", with the total
due) and those whose owners were mailed the foreclosure notice this year.
"""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile

from .common import Http, arcgis_query, centroid, slim_geometry

log = logging.getLogger(__name__)

ALBANY_LAYER = "https://services6.arcgis.com/mBzcjj7yrA6fBe9F/arcgis/rest/services/AC_DelinquentParcels/FeatureServer/0/query"
ALBANY_PAGE = "https://www.albanycountyny.gov/delinquenttaxlists-details"
ALBANY_MAP = "https://experience.arcgis.com/experience/5af02378e4a448398e9ba82c94bbb8c2"
KEEP = "(PropClsite >= 400 AND PropClsite < 500) OR (PropClsite >= 700 AND PropClsite < 800)"


def group_of(code: int) -> str:
    if code == 411:
        return "Apartments"
    if 700 <= code < 800:
        return "Industrial"
    return "Commercial"


def _pdf_text(http: Http, url: str) -> str:
    r = http.get(url)
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(r.content)
        f.flush()
        return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=120).stdout


def albany_lists(http: Http) -> tuple[dict[str, float | None], set[str], dict[str, str]]:
    """(in-foreclosure PINs -> total due, PINs mailed the foreclosure notice, list name -> URL)."""
    html = http.get(ALBANY_PAGE).text
    links = {re.sub(r"<[^>]+>|\s+", " ", t).strip(): u for u, t in
             re.findall(r'href="(https://content\.civicplus\.com/api/assets/ny-albanycounty/[0-9a-f-]{36})[^"]*"[^>]*>(.*?)</a>', html, re.S)}
    liens: dict[str, float | None] = {}
    mailed: set[str] = set()
    for name, url in links.items():
        if not re.search(r"lien|notice", name, re.I):
            continue
        text = _pdf_text(http, url)
        for line in text.splitlines():
            m = re.search(r"\b(\d{20})\b", line)
            if not m:
                continue
            if re.search(r"lien", name, re.I):
                amt = re.search(r"\$([\d,]+)\s*$", line)
                liens[m.group(1)] = float(amt.group(1).replace(",", "")) if amt else None
            else:
                mailed.add(m.group(1))
    return liens, mailed, links


def albany(http: Http) -> dict:
    errors: dict[str, str] = {}
    try:
        liens, mailed, links = albany_lists(http)
    except Exception as e:  # noqa: BLE001
        liens, mailed, links = {}, set(), {}
        errors["Albany lists"] = str(e)[:200]
    feats = arcgis_query(http, ALBANY_LAYER, KEEP, "*", geometry=True, n=None)
    props = []
    for f in feats:
        a = f.get("properties") or {}
        code = int(a.get("PropClsite") or 0)
        pin = (a.get("PIN_SBL") or "").strip()
        desc = re.sub(r"Apartmetnts", "Apartments", (a.get("PROPCLSDES") or "").split(" - ", 1)[-1]).strip()
        grp = group_of(code)
        if pin in liens:
            stage_txt, status = "In Albany County's tax foreclosure (lien years 2020-2022)", "In county tax foreclosure"
        elif pin in mailed:
            stage_txt, status = "Foreclosure notice mailed by Albany County (2026)", "Tax foreclosure notice mailed"
        else:
            stage_txt, status = "On Albany County's delinquent tax list", "Delinquent county taxes"
        num, street = (a.get("Prcl_Numb") or "").strip(), (a.get("PRCLSTREET") or "").strip()
        p = {
            "property_id": f"ny:tax:albany:{pin or a.get('PrintKey')}",
            "state": "NY", "stage": "tsc", "tsc_status": "open", "tsc_kind": "ny_county",
            "category": "target", "category_reason": f"NY property class {code} ({desc.lower()})",
            "prop_class": str(code), "class_label": f"{code} {desc}", "class_system": "NYS Real Property System property class",
            "pa_group": grp, "county": "Albany", "muni": a.get("PrclMuni"),
            "street": (f"{num} {street}".strip() or a.get("Parcel_Loc") or "").upper(),
            "city": re.sub(r"^(City|Town|Village) of ", "", a.get("PrclMuni") or "").upper(),
            "owner": a.get("OWNERNAME"), "parcel_id": a.get("PrintKey"), "sbl": pin,
            "net_value": a.get("TotAssess"), "land_val": a.get("LandAssess"), "yr_constr": a.get("YEARBLT") or None,
            "calc_acre": a.get("Acres") or None, "amount": liens.get(pin), "latest_status": status,
            "tax_stage": stage_txt, "deed_ref": a.get("DEEDREF"),
            "sale_kind": "County tax foreclosure (in rem)",
            "source": "Albany County Division of Finance delinquent tax parcels",
            "detail_url": ALBANY_MAP, "list_url": ALBANY_PAGE,
        }
        c = centroid(f.get("geometry"))
        if c:
            p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
        g = slim_geometry(f.get("geometry"))
        if g:
            p["parcel_geom"] = g
        props.append(p)
    log.info("NY Albany tax: %d commercial/industrial/apartment parcels (%d in foreclosure case, %d mailed notices)",
             len(props), sum(1 for p in props if p["sbl"] in liens), sum(1 for p in props if p["sbl"] in mailed))
    return {"properties": props, "seen": len(feats), "errors": errors}


COUNTIES = {"Albany": albany}


def run(http: Http | None = None) -> dict:
    http = http or Http(delay=0.3, timeout=120)
    out = {"properties": [], "seen": 0, "errors": {}}
    for name, fn in COUNTIES.items():
        try:
            r = fn(http)
        except Exception as e:  # noqa: BLE001
            out["errors"][name] = str(e)[:200]
            continue
        out["properties"] += r["properties"]
        out["seen"] += r["seen"]
        out["errors"].update(r["errors"])
    return out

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
            "prop_class": str(code), "class_label": desc, "class_system": "NYS Real Property System property class",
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


ERIE_PAGE = "https://www3.erie.gov/ecrpts/auction-foreclosure-information"
STATE_PARCELS = "https://nysgeohub.ny.gov/arcgis/rest/services/Parcels/NYS_Tax_Parcels_Public/FeatureServer/1/query"


def print_key(k: str) -> str:
    """'100.210-2-20.000' (county list) -> '100.21-2-20' (state layer)."""
    parts = []
    for part in k.split("-"):
        if "." in part:
            a, b = part.split(".", 1)
            b = b.rstrip("0")
            part = f"{a}.{b}" if b else a
        parts.append(part)
    return "-".join(parts)


def parse_erie(text: str) -> list[dict]:
    out = []
    for b in re.split(r"\n(?=\d{6}\s+CERTIFICATE NO\.)", text)[1:]:
        m = re.match(r"(\d{6})\s+CERTIFICATE NO\.\s+(\d{6})\.(\S+)\s+In the (.+)", b)
        if not m:
            continue
        lines = b.splitlines()
        tot = re.search(r"Total\s+\$([\d,\.]+)", b)
        out.append({"serial": m.group(1), "swis": m.group(2), "print_key": print_key(m.group(3)), "muni": m.group(4).strip().title(),
                    "addr": lines[1][:40].strip() if len(lines) > 1 else "",
                    "total": float(tot.group(1).replace(",", "")) if tot else None})
    return out


def erie(http: Http) -> dict:
    """Erie County's newest filed In Rem list of delinquent tax liens (PDF), classed with the state parcel layer."""
    html = http.get(ERIE_PAGE).text
    m = re.search(r"In Rem (\d+)[^<]*Commenced", html)
    links = re.findall(r'href="([^"]*filed-list-of-delinquent-taxes[^"]*\.pdf)"', html, re.I)
    if not links:
        return {"properties": [], "seen": 0, "errors": {"Erie": "No filed list of delinquent taxes linked"}}
    url = links[0] if links[0].startswith("http") else "https://www3.erie.gov" + links[0]
    inrem = m.group(1) if m else ""
    recs = parse_erie(_pdf_text(http, url))
    by_swis: dict[str, list[dict]] = {}
    for r in recs:
        by_swis.setdefault(r["swis"], []).append(r)
    props = []
    for swis, rs in by_swis.items():
        for i in range(0, len(rs), 80):
            chunk = rs[i:i + 80]
            keys = ",".join("'" + r["print_key"].replace("'", "''") + "'" for r in chunk)
            feats = arcgis_query(http, STATE_PARCELS, f"SWIS='{swis}' AND PRINT_KEY IN ({keys})", "*", geometry=True, n=None)
            idx = {(f["properties"].get("PRINT_KEY") or ""): f for f in feats}
            for r in chunk:
                f = idx.get(r["print_key"])
                if not f:
                    continue
                a = f["properties"]
                code = int(str(a.get("PROP_CLASS") or "0")[:3] or 0) if str(a.get("PROP_CLASS") or "")[:3].isdigit() else 0
                if not (400 <= code < 500 or 700 <= code < 800):
                    continue
                desc = a.get("USED_AS_DESC") or ""
                p = {
                    "property_id": f"ny:tax:erie:{swis}:{r['print_key']}", "state": "NY", "stage": "tsc", "tsc_status": "open",
                    "tsc_kind": "ny_county", "category": "target", "category_reason": f"NY property class {code}",
                    "prop_class": str(code), "class_label": desc or None, "class_system": "NYS Real Property System property class",
                    "pa_group": group_of(code), "county": "Erie", "muni": r["muni"],
                    "street": (a.get("PARCEL_ADDR") or r["addr"]).upper(), "city": (a.get("MUNI_NAME") or "").upper(),
                    "owner": a.get("PRIMARY_OWNER"), "parcel_id": r["print_key"], "net_value": a.get("FULL_MARKET_VAL") or a.get("TOTAL_AV"),
                    "value_label": "Full market value (NYS)" if a.get("FULL_MARKET_VAL") else None,
                    "yr_constr": a.get("YR_BLT") or None, "calc_acre": a.get("ACRES") or None, "amount": r["total"],
                    "latest_status": "In county tax foreclosure", "sale_kind": "County tax foreclosure (in rem)",
                    "tax_stage": f"In Erie County's tax foreclosure (In Rem {inrem}, list filed with the County Clerk)",
                    "sheriff_number": f"In Rem {inrem} #{r['serial']}", "source": f"Erie County In Rem {inrem} list of delinquent taxes",
                    "detail_url": url, "list_url": ERIE_PAGE,
                }
                c = centroid(f.get("geometry"))
                if c:
                    p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
                g = slim_geometry(f.get("geometry"))
                if g:
                    p["parcel_geom"] = g
                props.append(p)
    log.info("NY Erie tax: %d of %d In Rem parcels are commercial/industrial/apartments", len(props), len(recs))
    return {"properties": props, "seen": len(recs), "errors": {}}


COUNTIES = {"Albany": albany, "Erie": erie}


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

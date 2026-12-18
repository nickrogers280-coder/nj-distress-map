"""Delaware County (PA) sheriff sales from the sheriff's own monthly PDF lists.

delcopa.gov/sheriff/real-estate links two PDFs each month: the current list ("Real Estate Sale for
<date>") and the continued list (earlier sales moved to this date). Each entry gives the municipality,
street address, court term & number, defendants, debt, plaintiff's attorney and a status line
(STAYED, CONTINUED TO <date>, PENDING COURT ORDER ...).

The lists carry no property class and Delaware County publishes no class in its GIS, so a sale is kept
for review when the first-named defendant is a business. Those are then checked against DVRPC's 2023
land use (the regional planning commission's parcel-level map): Commercial and Industrial are kept as
such, Multifamily kept for review (it includes rowhouses), and houses, churches and other uses are dropped. The parcel
outline comes from the county's assessment parcel layer, found from the geocoded address.
"""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from datetime import datetime

from .common import Http, centroid, first_party_entity, geocode, money, slim_geometry
from .pa import pa_class_fields

log = logging.getLogger(__name__)

PAGE = "https://delcopa.gov/sheriff/real-estate"
DVRPC_LU = "https://arcgis.dvrpc.org/portal/rest/services/Planning/DVRPC_LandUse_2023/FeatureServer/0/query"
PARCELS = "https://gis.delcopa.gov/arcgis/rest/services/AssessmentViewers/Parcels/MapServer/0/query"
_ENTRY = re.compile(r"^(\d{1,3}(?:-[A-Za-z]+\d{4})?)\.?\s{2,}")
_STATUS = re.compile(r"^(STAYED|CONTINUED.*|PEN(?:DING)?\s+CO.*|POSTPONED.*|SOLD.*|SETTLED.*|BANKRUPTCY.*|WITHDRAWN.*|CANCEL.*)$", re.I)


def sale_date_of(text: str) -> str | None:
    m = re.search(r"(?:Real Estate Sale|Continued List) for (\w+ \d{1,2}, \d{4})", text)
    return datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat() if m else None


def parse_list(text: str) -> list[dict]:
    """pdftotext -layout output of one list -> entries."""
    sale = sale_date_of(text)
    out, cur, cols = [], None, None
    for line in text.splitlines():
        if re.match(r"\s*No\.\s+Sold For", line):
            cols = {k: line.index(k) for k in ("Location", "Term", "Name", "Debt", "Attorney")}
            continue
        if not cols or not line.strip() or re.search(r"Real Estate Sale for|Continued List for", line):
            continue
        cut = lambda a, b=None: line[cols[a] - 2: (cols[b] - 2) if b else None].strip() if len(line) > cols[a] - 2 else ""
        m = _ENTRY.match(line)
        if m:
            cur = {"no": m.group(1), "sale_date": sale, "muni": cut("Location", "Term"), "term": cut("Term", "Name"),
                   "names": [cut("Name", "Debt")], "debt": money(cut("Debt", "Attorney")), "attorney": cut("Attorney"),
                   "address": "", "status": "Scheduled"}
            out.append(cur)
            continue
        if cur is None:
            continue
        st = line.strip()
        if _STATUS.match(st) and not line.startswith(" " * 5):
            cur["status"] = st.title()
            continue
        if not cur["address"] and re.match(r"\s{10,}\S", line) and len(line) > cols["Location"] and line[cols["Location"] - 2:cols["Term"] - 2].strip():
            cur["address"] = line[cols["Location"] - 2:cols["Term"] - 2].strip().strip(", ")
            if not cur["term"]:
                cur["term"] = cut("Term", "Name")
        elif not cur["muni"] and line[:cols["Term"] - 2].strip() and not cur["address"]:
            cur["muni"] = line[:cols["Term"] - 2].strip()
        nm = cut("Name", "Debt")
        if nm:
            cur["names"].append(nm)
    for e in out:
        e["defendant"] = "; ".join(re.sub(r"\s+", " ", n).strip(" -") for n in e.pop("names") if n.strip(" -"))
        m = re.search(r"CONT\w*\s+(?:TO\s+)?([A-Z]+)\s+(\d{1,2}),?\s+(\d{4})", e["status"].upper())
        if m:
            mon = {"FEBRARY": "FEBRUARY", "FEBRAURY": "FEBRUARY"}.get(m.group(1), m.group(1))
            try:
                e["sale_date"] = datetime.strptime(f"{mon} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat()
                e["status"] = "Postponed"
            except ValueError:
                pass
        e["muni"] = re.sub(r"\s+(Twp|Boro|Borough|Township)\.?$", "", e["muni"], flags=re.I).strip() or e["muni"]
    return out


def list_urls(http: Http) -> list[str]:
    html = http.get(PAGE).text
    urls = re.findall(r'href="([^"]*(?:CURRENT|CONT)[^"]*LIST[^"]*\.pdf)"', html, re.I)
    return [("https://delcopa.gov" + u) if u.startswith("/") else u for u in dict.fromkeys(urls)]


def pdf_text(http: Http, url: str) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(http.get(url).content)
        f.flush()
        return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=120).stdout


def parcel_at(http: Http, lat: float, lon: float) -> dict | None:
    d = http.json(PARCELS, params={"geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint", "inSR": "4326",
                                    "spatialRel": "esriSpatialRelIntersects", "outFields": "PIN,CALCULATEDACREAGE",
                                    "returnGeometry": "true", "outSR": "4326", "f": "geojson"})
    feats = d.get("features") or []
    return feats[0] if feats else None


def dvrpc_use(http: Http, lat: float, lon: float) -> tuple[str, str] | None:
    d = http.json(DVRPC_LU, params={"geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint", "inSR": "4326",
                                     "spatialRel": "esriSpatialRelIntersects", "outFields": "lu23catn,lu23subn",
                                     "returnGeometry": "false", "f": "json"})
    f = d.get("features") or []
    return (f[0]["attributes"]["lu23catn"], f[0]["attributes"]["lu23subn"]) if f else None


def dvrpc_group(cat: str, sub: str) -> str | None:
    if cat == "Commercial":
        return "Commercial"
    if cat == "Industrial":
        return "Industrial"
    if cat == "Residential" and "Multifamily" in sub:
        return "Apartments"
    if cat == "Residential" and "Mixed-Use" in sub:
        return "Commercial"
    return None


def run() -> dict:
    http = Http(delay=0.3)
    errors, props, seen = {}, [], 0
    try:
        urls = list_urls(http)
    except Exception as e:  # noqa: BLE001
        return {"properties": [], "seen": 0, "errors": {"Delaware": str(e)[:200]}}
    entries = []
    for u in urls:
        try:
            entries += parse_list(pdf_text(http, u))
        except Exception as e:  # noqa: BLE001
            errors[f"Delaware {u.rsplit('/', 1)[-1]}"] = str(e)[:200]
    for e in entries:
        seen += 1
        if re.match(r"Stayed|Sold|Settled|Withdrawn|Cancel", e["status"], re.I):
            continue
        if not first_party_entity(e["defendant"]):
            continue
        p = {"property_id": f"pa:delco:{e['term']}", "state": "PA", "county": "Delaware", "category": "possible",
             "category_reason": "Delaware County publishes no property class online; owner is a business entity",
             **pa_class_fields("", None, None, "No county class online"),
             "street": e["address"].title(), "muni": e["muni"].title(), "city": e["muni"].upper(),
             "sale_date": e["sale_date"], "latest_status": e["status"], "status_history": [[e["status"], e["sale_date"]]],
             "defendant": e["defendant"], "attorney": e["attorney"], "judgment": e["debt"], "docket": e["term"],
             "sheriff_number": e["no"], "source": "Delaware County Sheriff (monthly sale list PDF)", "list_url": PAGE}
        try:
            g = geocode(http, re.sub(r"\s*\(.*$", "", e["address"]), e["muni"], "PA")
            if g:
                p["lat"], p["lon"], p["geo_source"] = round(g[0], 6), round(g[1], 6), "address"
                f = parcel_at(http, *g)
                if f:
                    p["parcel_id"] = f["properties"].get("PIN")
                    c = centroid(f["geometry"])
                    if c:
                        p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
                    p["parcel_geom"] = slim_geometry(f["geometry"])
                lu = dvrpc_use(http, p["lat"], p["lon"])
                if lu:
                    grp = dvrpc_group(*lu)
                    if not grp:
                        continue
                    if grp == "Apartments":
                        # DVRPC's "Multifamily" also covers twins and rowhouses, so 5+ units isn't certain: review.
                        p.update(pa_class_fields("", lu[0], lu[1], "DVRPC 2023 land use (county publishes no class)"))
                        p["category_reason"] = f"DVRPC 2023 land use: {lu[1]} (includes rowhouses; unit count not published)"
                    else:
                        p.update(pa_class_fields(grp, lu[0], lu[1], "DVRPC 2023 land use (county publishes no class)"))
                        p["category"], p["category_reason"] = "target", f"DVRPC 2023 land use: {lu[1]}"
        except Exception as ex:  # noqa: BLE001
            errors[f"Delaware {e['address'][:40]}"] = str(ex)[:200]
        props.append(p)
    return {"properties": props, "seen": seen, "errors": errors}

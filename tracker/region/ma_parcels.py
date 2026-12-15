"""Massachusetts parcels and property classes, in Massachusetts' own terms.

Every MA assessor uses the Department of Revenue's statewide property-type classification codes
(the first three digits of USE_CODE; a fourth digit is a local sub-code):
  0xx mixed use (first digit after 0 = main use), 1xx residential (111 apartments 4-8 units,
  112 apartments 9+), 2xx open space, 3xx commercial (390s vacant commercial land), 4xx industrial
  (440s vacant industrial land), 5xx personal property, 6xx forest, 7xx agricultural,
  8xx recreational, 9xx exempt.
MassGIS publishes all 351 cities and towns' assessor parcels in one statewide layer.
"""
from __future__ import annotations

import logging
import re

from .common import Http, arcgis_query, centroid, norm_street, slim_geometry

log = logging.getLogger(__name__)

PARCELS = ("https://services1.arcgis.com/hGdibHYSPO59RG1h/ArcGIS/rest/services/"
           "Massachusetts_Property_Tax_Parcels/FeatureServer/0/query")
FIELDS = ("LOC_ID,PROP_ID,MAP_PAR_ID,TOWN_ID,SITE_ADDR,ADDR_NUM,FULL_STR,CITY,ZIP,USE_CODE,USE_DESC,OWNER1,OWN_ADDR,OWN_CITY,"
          "OWN_STATE,OWN_ZIP,OWN_CO,TOTAL_VAL,LAND_VAL,BLDG_VAL,LOT_SIZE,LOT_UNITS,YEAR_BUILT,BLD_AREA,UNITS,STORIES,LS_DATE,"
          "LS_PRICE,LS_BOOK,LS_PAGE,ZONING,FY")

DOR_CLASS = {"0": "Mixed use", "1": "Residential", "2": "Open space", "3": "Commercial", "4": "Industrial",
             "5": "Personal property", "6": "Forest land", "7": "Agricultural", "8": "Recreational", "9": "Exempt"}


def dor_code(use_code: str | None) -> str:
    return re.sub(r"\D", "", str(use_code or ""))[:3]


def ma_group(use_code: str | None, units=None) -> tuple[str | None, str | None]:
    """DOR code -> (map filter group, MA class name). Group None = not tracked."""
    c = dor_code(use_code)
    if len(c) < 3:
        return None, None
    native = DOR_CLASS.get(c[0])
    if c in ("111", "112") or (c[0] == "1" and isinstance(units, (int, float)) and units >= 5 and c not in ("102",)):
        return "Apartments", "Residential"
    if c[0] == "0":
        # Mixed use: 013 = residential + commercial, 031 = commercial + residential, 014/041 with industrial...
        return ("Industrial" if "4" in c[1:] and "3" not in c[1:] else "Commercial"), "Mixed use"
    if c[0] == "3":
        return (None if c.startswith("39") else "Commercial"), native
    if c[0] == "4":
        return (None if c.startswith("44") else "Industrial"), native
    return None, native


class MAParcels:
    def __init__(self, http: Http):
        self.http = http

    def lookup(self, street: str, town: str) -> tuple[dict | None, dict | None]:
        """Geocode the address, then take the matching parcel within 80 m (statewide attribute searches are too slow)."""
        from .common import geocode
        s = norm_street(street)
        m = re.match(r"(\d+)[A-Z]?(?:\s*-\s*\d+[A-Z]?)?\s+(.*)", s)
        if not m:
            return None, None
        num, name = m.group(1), m.group(2)
        ll = geocode(self.http, street, town, "MA")
        if not ll:
            return None, None
        try:
            d = self.http.json(PARCELS, params={
                "geometry": f"{ll[1]},{ll[0]}", "geometryType": "esriGeometryPoint", "inSR": "4326",
                "spatialRel": "esriSpatialRelIntersects", "distance": 80, "units": "esriSRUnit_Meter",
                "outFields": FIELDS, "returnGeometry": "true", "outSR": "4326", "f": "geojson"})
        except Exception as e:  # noqa: BLE001
            log.warning("MA parcel lookup failed for %s, %s: %s", street, town, e)
            return None, None
        key = (name.split() or [""])[0]
        feats = [f for f in d.get("features", [])
                 if str(f["properties"].get("ADDR_NUM") or "").split("-")[0].strip() == num
                 and key in norm_street(f["properties"].get("FULL_STR") or f["properties"].get("SITE_ADDR"))]
        if not feats:
            return None, None
        # Condos and multi-building lots return several records; the commercial / most valuable one leads.
        best = max(feats, key=lambda f: (norm_street(f["properties"].get("SITE_ADDR")) == s,
                                         ma_group(f["properties"].get("USE_CODE"))[0] is not None,
                                         f["properties"].get("TOTAL_VAL") or 0))
        return best["properties"], best.get("geometry")


def apply(p: dict, a: dict | None, geom: dict | None) -> None:
    if a:
        grp, native = ma_group(a.get("USE_CODE"), a.get("UNITS"))
        code = dor_code(a.get("USE_CODE"))
        p.update({
            "pa_group": grp or "", "prop_class": native, "class_label": f"{code} {a.get('USE_DESC') or ''}".strip(),
            "class_system": "Massachusetts DOR property type code (assessor, via MassGIS)",
            "owner": a.get("OWNER1"), "owner_mailing": ", ".join(str(x).strip() for x in [a.get("OWN_ADDR"), a.get("OWN_CITY"),
                                                                                         a.get("OWN_STATE"), a.get("OWN_ZIP")] if x),
            "net_value": a.get("TOTAL_VAL"), "value_label": f"Assessed value (FY{a.get('FY')})" if a.get("FY") else "Assessed value",
            "land_val": a.get("LAND_VAL"), "imprvt_val": a.get("BLDG_VAL"),
            "calc_acre": a.get("LOT_SIZE") if (a.get("LOT_UNITS") or "A").upper().startswith("A") else
                         (round(a["LOT_SIZE"] / 43560, 3) if a.get("LOT_SIZE") else None),
            "yr_constr": a.get("YEAR_BUILT") or None,
            "bldg_desc": " · ".join(x for x in [a.get("USE_DESC") or "", f"{int(a['BLD_AREA']):,} SF" if a.get("BLD_AREA") else "",
                                                f"{int(a['UNITS'])} units" if a.get("UNITS") else "",
                                                f"{a['STORIES']} stories" if a.get("STORIES") else ""] if x),
            "land_desc": f"Zoning {a['ZONING']}" if a.get("ZONING") else None,
            "last_sale_price": a.get("LS_PRICE") or None,
            "last_sale_date": (f"{a['LS_DATE'][:4]}-{a['LS_DATE'][4:6]}-{a['LS_DATE'][6:8]}" if re.fullmatch(r"\d{8}", str(a.get("LS_DATE") or "")) else None),
            "parcel_id": a.get("MAP_PAR_ID") or a.get("PROP_ID") or a.get("LOC_ID"),
        })
        p.update({k: v for k, v in p.items()})
    if geom:
        c = centroid(geom)
        if c:
            p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
        g = slim_geometry(geom)
        if g:
            p["parcel_geom"] = g


# ---------------------------------------------------------------- owner index
# MassGIS can't search by owner name fast enough, but USE_CODE is indexed: so we keep our own list of every
# commercial, industrial, apartment and mixed-use parcel (owner, address, town, object id), refreshed weekly.
INDEX_WHERE = ["USE_CODE LIKE '3%'", "USE_CODE LIKE '4%'", "USE_CODE LIKE '0%'", "USE_CODE LIKE '111%'", "USE_CODE LIKE '112%'"]
_SUFFIXES = r"\b(LLC|L L C|INC|INCORPORATED|CORP|CORPORATION|LP|LLP|LTD|CO|COMPANY|TRUST|TRUSTEE|TRUSTEES|REALTY TRUST|NOMINEE|THE)\b"


def owner_key(name: str | None) -> str:
    n = re.sub(r"[^A-Z0-9 ]", " ", (name or "").upper().replace("&", " AND "))
    n = re.sub(_SUFFIXES, " ", n)
    return re.sub(r"\s+", " ", n).strip()


def build_owner_index(http: Http) -> list[list]:
    rows = []
    for where in INDEX_WHERE:
        off = 0
        while True:
            d = http.json(PARCELS, params={"where": where, "outFields": "OBJECTID,OWNER1,SITE_ADDR,CITY,USE_CODE",
                                           "returnGeometry": "false", "f": "json", "resultOffset": off,
                                           "resultRecordCount": 2000, "orderByFields": "OBJECTID"})
            feats = d.get("features", [])
            for f in feats:
                a = f["attributes"]
                if a.get("OWNER1") and ma_group(a.get("USE_CODE"))[0]:
                    rows.append([a["OBJECTID"], a.get("OWNER1"), a.get("SITE_ADDR"), a.get("CITY"), a.get("USE_CODE")])
            if not d.get("exceededTransferLimit") and len(feats) < 2000:
                break
            off += len(feats)
        log.info("MA owner index: %s -> %d parcels so far", where, len(rows))
    return rows


class OwnerIndex:
    def __init__(self, path, http: Http, max_age_days: int = 7):
        import gzip
        import json
        import os
        import time
        self.http = http
        fresh = os.path.exists(path) and time.time() - os.path.getmtime(path) < max_age_days * 86400
        rows = None
        if fresh:
            try:
                rows = json.load(gzip.open(path, "rt"))
            except Exception:  # noqa: BLE001
                rows = None
        if rows is None:
            try:
                rows = build_owner_index(http)
                with gzip.open(path, "wt") as f:
                    json.dump(rows, f, separators=(",", ":"))
            except Exception as e:  # noqa: BLE001
                log.warning("MA owner index build failed: %s", e)
                rows = json.load(gzip.open(path, "rt")) if os.path.exists(path) else []
        self.by_owner: dict[str, list] = {}
        for r in rows:
            self.by_owner.setdefault(owner_key(r[1]), []).append(r)
        log.info("MA owner index: %d parcels, %d owners", len(rows), len(self.by_owner))

    def find(self, borrower: str) -> list[list]:
        """Parcels owned by the borrower (exact owner name, after dropping LLC/Inc/Trust and punctuation)."""
        out = []
        for part in re.split(r"\s*(?:;|\band\b(?= [A-Z0-9][\w&]* (?:LLC|INC|CORP|TRUST)))\s*", borrower):
            part = re.sub(r"\(.*?\)|,?\s*(?:as\s+)?Trustees?\b.*$|,?\s*\bof the\b.*$", "", part, flags=re.I)
            k = owner_key(part)
            if len(k) >= 4:
                out += self.by_owner.get(k, [])
        return out

    def features(self, object_ids: list[int]) -> list[dict]:
        if not object_ids:
            return []
        d = self.http.json(PARCELS, params={"objectIds": ",".join(str(i) for i in object_ids[:50]), "outFields": FIELDS,
                                            "returnGeometry": "true", "outSR": "4326", "f": "geojson"})
        return d.get("features", [])

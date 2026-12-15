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
        s = norm_street(street)
        m = re.match(r"(\d+)[A-Z]?(?:\s*-\s*\d+[A-Z]?)?\s+(.*)", s)
        if not m or not town:
            return None, None
        num, name = m.group(1), m.group(2)
        words = [w for w in name.split() if len(w) > 2 and w not in ("AVE", "RD", "ST", "DR", "LN", "BLVD", "HWY", "PKWY", "TPKE", "WAY")]
        key = max(words, key=len) if words else (name.split() or [""])[0]
        safe = lambda x: x.replace("'", "''")
        where = f"CITY='{safe(town.upper())}' AND ADDR_NUM='{num}' AND FULL_STR LIKE '%{safe(key)}%'"
        try:
            feats = arcgis_query(self.http, PARCELS, where, FIELDS, geometry=True, n=25)
            if not feats:      # village names (e.g. 'Hyannis') aren't the assessor's town; drop the town
                feats = arcgis_query(self.http, PARCELS, f"ADDR_NUM='{num}' AND FULL_STR LIKE '%{safe(key)}%' AND "
                                                         f"(SITE_ADDR LIKE '{num} %')", FIELDS, geometry=True, n=10)
                feats = [f for f in feats if norm_street(f["properties"].get("SITE_ADDR")) == s] if len(feats) > 1 else feats
        except Exception as e:  # noqa: BLE001
            log.warning("MA parcel lookup failed (%s): %s", where, e)
            return None, None
        if not feats:
            return None, None
        # Condos and multi-building lots return several records; the commercial/most valuable one leads.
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

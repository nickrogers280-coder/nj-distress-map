"""Pennsylvania county parcels: find a listing's tax parcel and read its class in the county's own terms.

Each PA county keeps its own assessment roll with its own codes. Most use a one-letter property
class (C commercial, I industrial, R residential, A agricultural/farm, E exempt, V vacant...) plus
a county land-use code. PASDA (Penn State's PA Spatial Data Access) republishes many counties'
parcel layers; this table says, per county, which layer and which fields to read.
"""
from __future__ import annotations

import logging
import re

from .common import Http, arcgis_query, centroid, norm_street, slim_geometry
from .pa import pa_class_fields

log = logging.getLogger(__name__)

PASDA = "https://services.pasda.psu.edu/server/rest/services/pasda/{c}County/MapServer/{lid}/query"

# county: layer id and fields. class = one-letter property class, use = county land-use code,
# addr = situs address field (street number + name), pid = parcel id, value = total value.
COUNTY = {
    "Chester":    dict(lid=11, cls="CLASS", use="LUC", addr="LOC_ADDRES", pid="UPI", owner="OWN1", value="TOT_ASSESS",
                       value_label="Assessed value (county)", mail=("ADDR1", "ADDR2", "ZIP1"), acres="ACRE_PLAN_"),
    "Montgomery": dict(lid=14, cls="CLASS", use="LAND_USE", addr="LOCATION1", pid="PARCEL", owner="OWN1", value="TOTAL_APPR",
                       value_label="Appraised value (county)", mail=("ADDR1", "ADDR3"), acres="LAND_ACRES", year="YEAR_BUILT",
                       units="COMM_UNITS", area="COMM_AREA", type="USE_TYPE"),
    "Berks":      dict(lid=6, cls="CLASS", use="LANDUSE", addr="FULLSITEAD", pid="PROPID", owner="NAME1", value="VALUTOTAL",
                       value_label="Assessed value (county)", mail=("FULLMAILAD",), acres="ACREAGE", desc="DESCR2"),
    "York":       dict(lid=31, cls="CLASS", use="LUC", addr="PROPADR", pid="PIDN", owner="OWNER_FULL", value="APRTOTAL",
                       value_label="Appraised value (county)", mail=("MAIL_ADDR1", "MAIL_ADDR2", "MAIL_ADDR3"), acres="ACRES",
                       year="YRBLT", type="COMM_STRUC"),
    "Bedford":    dict(lid=0, cls="LAND_USE_C", use="LAND_USE_1", addr="SITUS_DESC", pid="MAP_NO", owner="OWNER_NAME",
                       value="TOT_VAL", value_label="Assessed value (county)", mail=("OWNER_ADDR", "OWNER_CITY", "OWNER_STAT"),
                       acres="ACRES", year="YEAR_BUILT"),
    "Indiana":    dict(lid=5, cls="PROPERTY_T", use="LAND_USE_C", addr="COMBINED_S", pid="PARCEL_ID", owner="SHORT_NAME",
                       value="NEW_MV_TOT", value_label="Market value (county)", mail=("ADDRESS_1", "CITY", "STATE"), acres="ACRES"),
    "Wyoming":    dict(lid=2, cls="Property_T", use="Std_Land_U", addr="Situs_Addr", pid="Pin", owner="Owner", value="TOTAL_FAV",
                       value_label="Fair assessed value (county)", mail=("Mailing__1", "City", "State"), acres="Deeded_Acr",
                       year="Year_Built"),
    "Butler":     dict(lid=0, cls=None, use="luc", addr="Paddr1", pid="DPIN", owner="Own1", value="AssessedVa",
                       value_label="Assessed value (county)", mail=("Paddr3",)),
    # Geometry and owner only (no property class we can read):
    "Bucks":      dict(lid=17, cls=None, use="LAND_USE_C", addr="ADDRESS", pid="PARCEL_NUM", owner="OWNER1", value="TOTAL_VALU",
                       value_label="Assessed value (Bucks base-year roll, well below market)", acres=None, muni="MUNICIPALI"),
    "Franklin":   dict(lid=0, cls=None, use="LAND_USE_C", addr="SITUSAddre", pid="Name", owner="FULL_OWNER", value=None,
                       mail=("OWNER_AD_1", "OWNER_CITY", "OWNER_STAT"), year="YEAR_BUILT"),
    "Adams":      dict(lid=2, cls="PROPERTY_T", use=None, addr="COMBINED_S", pid="Parcel_ID", owner="SHORT_NAME", value=None),
    "Dauphin":    dict(lid=0, cls=None, use="py_used_co", addr="address1", pid="property_i", owner="last_name", value=None),
    "Venango":    dict(lid=1, cls="PropertyTy", use="PropertyTy", addr="Situs", pid="ParcelNumb", owner=None, value=None),
    # Outlines only, matched by parcel number:
    "Lehigh":     dict(lid=5, cls=None, use=None, addr=None, pid="PIN", owner=None, value=None,
                       pid_norm=lambda x: re.sub(r"-\d+$", "", x.split(" AND ")[0].strip())),
    "Lancaster":  dict(lid=21, cls=None, use=None, addr=None, pid="ACCOUNT", owner=None, value=None,
                       pid_norm=lambda x: re.sub(r"\D", "", x)),
    "Lycoming":   dict(lid=0, cls=None, use=None, addr=None, pid="TXID_NMBR", owner=None, value=None),
}

LETTER = {"C": "Commercial", "I": "Industrial", "R": "Residential", "A": "Agricultural", "F": "Agricultural",
          "E": "Exempt", "V": "Vacant land", "L": "Land", "U": "Utility", "M": "Mixed use", "P": "Public utility"}


def letter_class(code: str | None) -> str | None:
    c = (code or "").strip().upper()
    if not c:
        return None
    if c in LETTER:
        return LETTER[c]
    m = re.match(r"^([A-Z])\b|^([A-Z])-", c)
    return LETTER.get((m.group(1) or m.group(2)) if m else "")


def group_for(native: str | None, use: str | None, units=None, type_: str | None = None) -> str | None:
    """County class (in its own words) -> map filter group. None = not tracked."""
    t = f"{use or ''} {type_ or ''}".upper()
    if native == "Industrial":
        return "Industrial"
    if native in ("Commercial", "Mixed use"):
        if re.search(r"APART|APT|MULTI", t) or (isinstance(units, (int, float)) and units >= 5):
            return "Apartments"
        if re.search(r"VACANT|LAND ONLY", t):
            return None
        return "Commercial"
    if native == "Residential" and (re.search(r"APART|APT", t) or (isinstance(units, (int, float)) and units >= 5)):
        return "Apartments"
    return None


class PAParcels:
    def __init__(self, http: Http):
        self.http = http

    def covered(self, county: str) -> bool:
        return county in COUNTY

    def has_class(self, county: str) -> bool:
        c = COUNTY.get(county)
        return bool(c and (c.get("cls") or county in ("Butler", "Dauphin")))

    def lookup(self, county: str, street: str, apn: str | None = None) -> tuple[dict | None, dict | None]:
        cfg = COUNTY.get(county)
        if not cfg:
            return None, None
        fails = self.__dict__.setdefault("_fails", {})
        if fails.get(county, 0) >= 3:  # that county's layer is down this run; don't spend minutes retrying it
            return None, None
        url = PASDA.format(c=county, lid=cfg["lid"])
        safe = lambda x: x.replace("'", "''")
        wheres = []
        if apn and cfg.get("pid") and not re.search(r"unknown|n/a", apn, re.I):
            key = cfg["pid_norm"](apn) if cfg.get("pid_norm") else apn.strip()
            wheres.append(f"{cfg['pid']} = '{safe(key)}'")
        s = norm_street(street)
        m = re.match(r"(\d+)[A-Z]?(?:\s*-\s*\d+)?\s+(.*)", s)
        if m and cfg.get("addr"):
            num, name = m.group(1), m.group(2)
            words = [w for w in name.split() if len(w) > 2 and w not in ("AVE", "RD", "ST", "DR", "LN", "BLVD", "HWY", "PIKE", "TPKE")]
            key = max(words, key=len) if words else (name.split() or [""])[0]
            wheres.append(f"UPPER({cfg['addr']}) LIKE '{num} %{safe(key)}%'")
        for where in wheres:
            try:
                feats = arcgis_query(self.http, url, where, "*", geometry=True, n=10)
            except Exception as e:  # noqa: BLE001
                log.warning("PA parcel lookup failed (%s, %s): %s", county, where, e)
                fails[county] = fails.get(county, 0) + 1
                if fails[county] >= 3:
                    log.warning("PA parcel layer for %s is failing; skipping it for the rest of this run", county)
                    return None, None
                continue
            if feats:
                best = max(feats, key=lambda f: norm_street(str(f["properties"].get(cfg.get("addr") or "") or "")) == s)
                return self._props(county, cfg, best["properties"]), best.get("geometry")
        return None, None

    @staticmethod
    def _props(county: str, cfg: dict, a: dict) -> dict:
        g = lambda k: (a.get(cfg[k]) if cfg.get(k) else None)
        code = str(g("cls") or "").strip()
        use = str(g("use") or "").strip()
        # Counties without a class field (Dauphin 'C01', 'R03'; Butler 'C-xx') carry the class letter in the use code.
        native = letter_class(code) or (letter_class(use[:1]) if not cfg.get("cls") and re.match(r"^[CIR][\d-]", use) else None)
        clean = lambda v: v.strip() if isinstance(v, str) else v
        mailing = ", ".join(str(clean(a.get(k)) or "") for k in cfg.get("mail", ()) if str(clean(a.get(k)) or "").strip())
        out = {
            "native_class": native, "class_code": code or None, "use_code": use or None,
            "group": group_for(native, use or code, a.get(cfg["units"]) if cfg.get("units") else None,
                               a.get(cfg["type"]) if cfg.get("type") else None),
            "owner": clean(g("owner")) or None, "owner_mailing": mailing or None,
            "parcel_id": clean(g("pid")) or None, "net_value": g("value") or None,
            "value_label": cfg.get("value_label"), "calc_acre": a.get(cfg["acres"]) if cfg.get("acres") else None,
            "yr_constr": a.get(cfg["year"]) if cfg.get("year") and a.get(cfg["year"]) else None,
            "bldg_desc": " · ".join(x for x in [str(clean(a.get(cfg["type"])) or "") if cfg.get("type") else "",
                                                str(clean(a.get(cfg["desc"])) or "") if cfg.get("desc") else ""] if x),
            "street": (str(clean(g("addr")) or "").split("  ")[0].title() or None),
            "muni": (str(clean(a.get(cfg["muni"])) or "").title() or None) if cfg.get("muni") else None,
            "class_system": f"{county} County assessment (class {code or '?'}{', land use ' + use if use else ''}; via PASDA)",
        }
        return out


def apply(p: dict, info: dict | None, geom: dict | None) -> None:
    """Copy parcel facts onto a listing; class fields use the county's own terms."""
    if info:
        use_txt = f"Land use {info['use_code']}" if info.get("use_code") else None
        p.update({k: v for k, v in pa_class_fields(info.get("group"), info.get("native_class"), use_txt,
                                                     info.get("class_system")).items() if v not in (None, "")})
        for k in ("street", "muni"):
            if info.get(k) and not p.get(k):
                p[k] = info[k]
        for k in ("owner", "owner_mailing", "parcel_id", "net_value", "value_label", "calc_acre", "yr_constr", "bldg_desc"):
            if info.get(k) not in (None, "", 0):
                p[k] = info[k]
    if geom:
        c = centroid(geom)
        if c:
            p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
        g = slim_geometry(geom)
        if g:
            p["parcel_geom"] = g

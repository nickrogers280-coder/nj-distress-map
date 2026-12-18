"""Put Pennsylvania pins on their tax parcel.

Listings that arrive without a parcel outline (no class source matched, or the reader only had an
address) are placed on the county's own parcel map: the geocoded address is dropped onto the county
parcel layer (PASDA, or the county's GIS), the parcel under it (or, when the point lands in the street,
the nearby parcel carrying the same house number) is taken, and the pin moves to that parcel with its
outline. Philadelphia, Allegheny and the counties matched by parcel number already arrive outlined.
"""
from __future__ import annotations

import logging
import math
import re

from .common import Http, centroid, geocode, slim_geometry

log = logging.getLogger(__name__)

LAYERS = {
    "Beaver": {"url": "https://gis.beavercountypa.gov/server/rest/services/InfoAtlas/Parcels_with_Owner/MapServer/22/query",
               "addr": "Location_Number", "pid": "PIN", "use": "Landuse", "value": "Total_Mark_Value", "owner": "Owner_Name1"},
    "Allegheny": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/AlleghenyCounty/MapServer/25/query", "addr": None, "pid": "PIN"},
    "Bedford": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/BedfordCounty/MapServer/0/query", "addr": "SITUS_DESC", "pid": "MAP_NO"},
    "Berks": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/BerksCounty/MapServer/6/query", "addr": "FULLSITEAD", "pid": "PIN"},
    "Blair": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/BlairCounty/MapServer/2/query", "addr": None, "pid": None},
    "Bradford": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/BradfordCounty/MapServer/5/query", "addr": "ADDRESS", "pid": "NAME"},
    "Bucks": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/BucksCounty/MapServer/17/query", "addr": "ADDRESS", "pid": "PARCEL_NUM"},
    "Butler": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/ButlerCounty/MapServer/0/query", "addr": None, "pid": "PIN"},
    "Cambria": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/CambriaCounty/MapServer/13/query", "addr": None, "pid": "PARCELID"},
    "Carbon": {"url": "https://gis.carboncounty.com/arcgis/rest/services/Parcels_Universal/MapServer/0/query", "addr": "Location", "pid": "PIN"},
    "Centre": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/CentreCounty/MapServer/0/query", "addr": "LOCATION", "pid": None},
    "Chester": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/ChesterCounty/MapServer/11/query", "addr": "LOC_ADDRES", "pid": "UPI"},
    "Columbia": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/ColumbiaCounty/MapServer/2/query", "addr": None, "pid": "PIN"},
    "Crawford": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/CrawfordCounty/MapServer/18/query", "addr": None, "pid": None},
    "Cumberland": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/CumberlandCounty/MapServer/4/query", "addr": None, "pid": None},
    "Dauphin": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/DauphinCounty/MapServer/0/query", "addr": "address1", "pid": "UPI"},
    "Delaware": {"url": "https://gis.delcopa.gov/arcgis/rest/services/AssessmentViewers/Parcels/MapServer/0/query", "addr": None, "pid": "PIN"},
    "Fayette": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/FayetteCounty/MapServer/2/query", "addr": None, "pid": None},
    "Forest": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/ForestCounty/MapServer/3/query", "addr": "SITUS", "pid": "PARCEL"},
    "Franklin": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/FranklinCounty/MapServer/0/query", "addr": "SITUSAddre", "pid": "Name"},
    "Fulton": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/FultonCounty/MapServer/0/query", "addr": None, "pid": "PIN"},
    "Indiana": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/IndianaCounty/MapServer/5/query", "addr": "COMBINED_S", "pid": "PARCEL_ID"},
    "Juniata": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/JuniataCounty/MapServer/0/query", "addr": None, "pid": "PIN"},
    "Lancaster": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/LancasterCounty/MapServer/21/query", "addr": None, "pid": "ACCOUNT"},
    "Lehigh": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/LehighCounty/MapServer/5/query", "addr": "SITUS_ADDR", "pid": "PIN"},
    "Lycoming": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/LycomingCounty/MapServer/0/query", "addr": "SITUS", "pid": "PARCEL"},
    "Mercer": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/MercerCounty/MapServer/0/query", "addr": "Situs_Desc", "pid": "Parcel_Id"},
    "Mifflin": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/MIfflinCounty/MapServer/0/query", "addr": None, "pid": "ACCOUNT"},
    "Monroe": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/MonroeCounty/MapServer/1/query", "addr": None, "pid": "MAPNUMBER"},
    "Montgomery": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/MontgomeryCounty/MapServer/14/query", "addr": "LOCATION1", "pid": "PARCEL"},
    "Montour": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/MontourCounty/MapServer/2/query", "addr": None, "pid": "PIN"},
    "Perry": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/PerryCounty/MapServer/1/query", "addr": None, "pid": "PIN"},
    "Snyder": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/SnyderCounty/MapServer/10/query", "addr": None, "pid": "PIN"},
    "Union": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/UnionCounty/MapServer/10/query", "addr": None, "pid": "Parcel"},
    "Venango": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/VenangoCounty/MapServer/1/query", "addr": "Situs", "pid": "ParcelNumb"},
    "Washington": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/WashingtonCounty/MapServer/7/query", "addr": None, "pid": "PIN"},
    "Wyoming": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/WyomingCounty/MapServer/2/query", "addr": "Situs_Addr", "pid": "Pin"},
    "York": {"url": "https://services.pasda.psu.edu/server/rest/services/pasda/YorkCounty/MapServer/31/query", "addr": "PROPADR", "pid": "PARCEL"},
}


def _query(http: Http, url: str, lon: float, lat: float, d: float, fields: str) -> list[dict]:
    params = {"geometry": f"{lon - d},{lat - d},{lon + d},{lat + d}" if d else f"{lon},{lat}",
              "geometryType": "esriGeometryEnvelope" if d else "esriGeometryPoint", "inSR": "4326",
              "spatialRel": "esriSpatialRelIntersects", "outFields": fields or "OBJECTID",
              "returnGeometry": "true", "outSR": "4326", "f": "geojson", "where": "1=1"}
    return (http.json(url, params=params) or {}).get("features") or []


_RES = re.compile(r"single family|two family|dwelling|mobile home|condominium|household|undeveloped|vacant|religious|"
                  r"agricultur|right-of-way|park|water area|school|college|correction|military|cemeter", re.I)
_IND = re.compile(r"manufactur|mill|foundr|steel|smelting|refin|mining|warehous|freight|chemical|products|industr", re.I)
_APT = re.compile(r"apartment|rooming|boarding|group quarters", re.I)


def use_group(use: str) -> str | None:
    """County land-use description -> PA filter group (None = not tracked)."""
    u = use or ""
    if not u or u == "None" or _RES.search(u):
        return None
    if _APT.search(u):
        return "Apartments"
    if _IND.search(u):
        return "Industrial"
    return "Commercial"


def snap(http: Http, p: dict) -> bool:
    """Move a PA property onto its parcel. Returns True when an outline was found."""
    if p.get("parcel_geom"):
        return False
    cfg = LAYERS.get(p.get("county") or "")
    if not cfg:
        return False
    if p.get("lat") is None and p.get("street"):
        ll = geocode(http, p["street"], p.get("city") or p.get("muni") or "", "PA", p.get("zip") or "")
        if ll:
            p["lat"], p["lon"], p["geo_source"] = ll[0], ll[1], "address"
    if p.get("lat") is None:
        return False
    lat, lon = float(p["lat"]), float(p["lon"])
    fields = ",".join(x for x in (cfg.get("addr"), cfg.get("pid"), cfg.get("use"), cfg.get("value"), cfg.get("owner")) if x)
    feats = []
    if p.get("parcel_id") and cfg.get("pid"):
        key = re.sub(r"[^0-9A-Za-z.\-]", "", str(p["parcel_id"]).split("&")[0])
        try:
            feats = (http.json(cfg["url"], params={"where": f"{cfg['pid']}='{key}'", "outFields": fields, "returnGeometry": "true",
                                                    "outSR": "4326", "f": "geojson"}) or {}).get("features") or []
        except Exception:  # noqa: BLE001
            feats = []
    if not feats:
        feats = _query(http, cfg["url"], lon, lat, 0, fields)
    if not feats:
        # A geocoded point often lands in the street: look around it for the lot with the same house number.
        feats = _query(http, cfg["url"], lon, lat, 0.00035, fields)
        num = (re.match(r"\s*(\d+)", p.get("street") or "") or [None, None])[1]
        if cfg.get("addr") and num:
            same = [f for f in feats if re.match(rf"\s*0*{num}\b", str((f.get("properties") or {}).get(cfg["addr"]) or ""))]
            if same:
                feats = same

        def dist(f):
            c = centroid(f.get("geometry"))
            return math.hypot((c[0] - lat), (c[1] - lon) * math.cos(math.radians(lat))) if c else 9
        feats = sorted(feats, key=dist)[:1]
        if feats and dist(feats[0]) > 0.0006:          # ~65 m: too far to be the same lot
            return False
    if not feats:
        return False
    f = feats[0]
    g = slim_geometry(f.get("geometry"))
    c = centroid(f.get("geometry"))
    if not g or not c:
        return False
    p["parcel_geom"] = g
    p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
    a = f.get("properties") or {}
    pid = a.get(cfg.get("pid") or "")
    if pid and not p.get("parcel_id"):
        p["parcel_id"] = str(pid).strip()
    # Counties whose parcel layer carries the assessor's land use also settle "needs review" listings.
    if cfg.get("use") and not p.get("pa_group"):
        use = str(a.get(cfg["use"]) or "")
        grp = use_group(use)
        if grp is None and use and use != "None":
            p["_drop"] = f"County land use: {use.title()}"
        elif grp:
            p.update({"pa_group": grp, "prop_class": grp, "class_label": use.title(), "category": "target",
                      "class_system": f"{p.get('county')} County assessment land use", "category_reason": f"County land use: {use.title()}"})
        if cfg.get("value") and a.get(cfg["value"]) and not p.get("net_value"):
            p["net_value"], p["value_label"] = a[cfg["value"]], "Market value (county)"
        if cfg.get("owner") and a.get(cfg["owner"]) and not p.get("owner"):
            p["owner"] = a[cfg["owner"]]
    return True


def snap_all(http: Http, props: list[dict]) -> int:
    """Snap every listing; listings the county's land use shows as houses or vacant land are removed."""
    n = 0
    for p in props:
        try:
            n += snap(http, p)
        except Exception as e:  # noqa: BLE001
            log.warning("Parcel snap failed for %s: %s", p.get("street"), e)
    dropped = [p for p in props if p.get("_drop")]
    for p in dropped:
        log.info("Dropped %s, %s: %s", p.get("street"), p.get("county"), p["_drop"])
    props[:] = [p for p in props if not p.get("_drop")]
    return n

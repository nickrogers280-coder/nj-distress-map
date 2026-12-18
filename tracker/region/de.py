"""Delaware sheriff sales, classified in each county's own terms.

Delaware is a judicial-foreclosure state; every mortgage foreclosure ends in a sheriff sale.
All three county sheriffs publish on CivilView (the same system NJ sheriffs use). Each listing
gives the tax parcel number, which we classify with that county's own assessment data:

  New Castle  County assessment PROPCLASS on the county parcel layer
              (COMMERCIAL / INDUSTRIAL / APARTMENT / RESIDENTIAL / FARMLAND / EXEMPT / UTILITY).
  Kent        County assessment "Property Use" on the county parcel layer
              (e.g. "Retail", "Office - General", "Industrial - Warehousing", "Apartment (5-19)").
  Sussex      Sussex publishes no assessment class in its GIS, so the county zoning district at the
              parcel is used (C-1..C-5, B-1..B-3, CR-1 commercial; LI-1, LI-2, HI-1 industrial).
              Inside incorporated towns (no county zoning) a business-entity owner is shown for review.

Outlines come from FirstMap (Delaware's statewide parcel layer), keyed by the same parcel number.
"""
from __future__ import annotations

import logging
import re

from ..civilview import CivilViewClient, parse_date
from .common import Http, arcgis_query, centroid, first_party_entity, is_entity, slim_geometry
from .pa import _detail_props, parse_list_all

log = logging.getLogger(__name__)

COUNTIES = {24: "New Castle", 4: "Kent", 12: "Sussex"}
NCC_PARCELS = "https://gis.nccde.org/agsserver/rest/services/BaseMaps/Base_Layers/MapServer/0/query"
KENT_PARCELS = "https://gis.kentcountyde.gov/server/rest/services/Parcels/Parcels/MapServer/0/query"
SUSSEX_ZONING = "https://maps.sussexcountyde.gov/server/rest/services/Hosted/Zoning_View/FeatureServer/1/query"
STATE_PARCELS = "https://enterprise.firstmap.delaware.gov/arcgis/rest/services/PlanningCadastre/DE_StateParcels/MapServer/0/query"
STATE_CENTROIDS = "https://hosting.firstmap.delaware.gov/hosting/rest/services/PlanningCadastre/DE_StateParcels_SP_Public/MapServer/1/query"

NCC_GROUP = {"COMMERCIAL": "Commercial", "INDUSTRIAL": "Industrial", "APARTMENT": "Apartments"}

_KENT_SKIP = re.compile(r"vacant land|ancillary|government|govt|religious|educational|cemeter|utility|infrastructure|"
                        r"railroad|telecommunications|cell tower|billboard|public safety|single family|multi family|"
                        r"mobile home|residential|agricultural(?! w/ commercial)|^none$", re.I)


def kent_group(use: str | None) -> str | None:
    """Kent County 'Property Use' -> map group (None = not tracked)."""
    u = (use or "").strip()
    if not u or _KENT_SKIP.search(u):
        return None
    if re.search(r"apartment|student housing|boarding", u, re.I):
        return "Apartments"
    if re.search(r"industrial", u, re.I):
        return "Industrial"
    return "Commercial"


def sussex_group(zone: str | None) -> str | None:
    z = (zone or "").upper().replace(" ", "")
    if re.match(r"(LI|HI)-?\d|C-5", z):
        return "Industrial"
    if re.match(r"(C|B)-?\d|CR-?1", z):
        return "Commercial"
    return None


def class_fields(group: str | None, native: str | None, label: str | None, system: str) -> dict:
    tidy = lambda x: " ".join(w[:1].upper() + w[1:].lower() if not re.search(r"\d", w) else w
                              for w in re.sub(r"\s+", " ", x).strip(" -").split()) if x else None
    return {"pa_group": group or "", "prop_class": tidy(native), "class_label": tidy(label), "class_system": system}


def split_de_address(addr: str) -> tuple[str, str, str]:
    """'23335 ZOAR ROAD Georgetown DE 19947' -> ('23335 Zoar Road', 'GEORGETOWN', '19947')."""
    from .pa import _SUFFIXES
    a = re.sub(r"^\*", "", re.sub(r"\s+", " ", addr or "").strip())
    m = re.match(r"^(.*?)[,\s]+DE\.?\s*(\d{5})?(?:-\d{4})?\b", a, re.I)
    if not m:
        return a.title(), "", ""
    words = m.group(1).replace(",", " ").split()
    cut = None
    for i, w in enumerate(words[:-1]):
        if w.upper().rstrip(".") in _SUFFIXES:
            cut = i
    if cut is None:
        cut = len(words) - 2
    street = re.sub(r"\s+A/?K/?A\b.*$", "", " ".join(words[:cut + 1]), flags=re.I).strip()
    return street.title(), " ".join(words[cut + 1:]).upper(), m.group(2) or ""


def _pin_keys(pin: str) -> list[str]:
    p = (pin or "").strip()
    return [x for x in dict.fromkeys([p, re.sub(r"[^0-9A-Za-z.\-]", "", p), re.sub(r"\D", "", p)]) if x]


class Classifier:
    def __init__(self, http: Http):
        self.http = http

    def state_parcel(self, pin: str) -> dict | None:
        for k in _pin_keys(pin):
            try:
                f = arcgis_query(self.http, STATE_PARCELS, f"PIN='{k}'", "PIN,COUNTY,ACRES", geometry=True, n=2)
            except Exception as e:  # noqa: BLE001
                log.warning("FirstMap parcel %s: %s", k, e)
                return None
            if f:
                return f[0]
        return None

    def new_castle(self, pin: str) -> tuple[dict | None, dict | None]:
        k = re.sub(r"\D", "", pin or "")
        if not k:
            return None, None
        f = arcgis_query(self.http, NCC_PARCELS, f"PRCLID='{k}'",
                         "PRCLID,ADDRESS,PROPCITY,PROPZIP,PROPCLASS,CNTCTLAST,OWNADDR,OWNADDR2,OWNCITY,OWNSTATE,OWNZIP,AREA,LOTSZ,SUBDIV",
                         geometry=True, n=None)
        return (f[0]["properties"], f[0].get("geometry")) if f else (None, None)

    def kent(self, pin: str) -> tuple[dict | None, dict | None]:
        for k in _pin_keys(pin):
            f = arcgis_query(self.http, KENT_PARCELS, f"Name='{k}'",
                             "Name,LOCATION,OWNERNAME,SECONDARYOWNER,MAILINGADDRESS,OWNERCITY,OWNERSTATE,OWNERZIP,"
                             "DEEDACREAGE,LANDASSESSMENT,IMPROVE,TOTALASSESSMENT,YearBuilt,PropertyUse,StructureType",
                             geometry=True, n=2)
            if f:
                return f[0]["properties"], f[0].get("geometry")
        return None, None

    def sussex_zone(self, lat: float, lon: float) -> dict | None:
        d = self.http.json(SUSSEX_ZONING, params={"geometry": f"{lon},{lat}", "geometryType": "esriGeometryPoint",
                                                   "inSR": "4326", "spatialRel": "esriSpatialRelIntersects",
                                                   "outFields": "type_,new_class", "returnGeometry": "false", "f": "json"})
        feats = d.get("features") or []
        return feats[0]["attributes"] if feats else None


def classify(cls: Classifier, county: str, pin: str, defendant: str) -> tuple[str | None, dict, str, dict]:
    """-> (category, class fields, reason, extra property fields incl. geometry)."""
    extra: dict = {}
    geom = None
    if county == "New Castle":
        a, geom = cls.new_castle(pin)
        if a:
            pc = (a.get("PROPCLASS") or "").strip().upper()
            grp = NCC_GROUP.get(pc)
            extra.update({"owner": a.get("CNTCTLAST"),
                          "owner_mailing": ", ".join(str(x).strip() for x in [a.get("OWNADDR"), a.get("OWNADDR2"), a.get("OWNCITY"),
                                                                             a.get("OWNSTATE"), a.get("OWNZIP")] if x and str(x).strip()),
                          "land_desc": f"Subdivision: {a['SUBDIV'].title()}" if a.get("SUBDIV") else None})
            if not grp:
                return None, {}, f"New Castle class {pc.title() or 'unknown'}", extra
            return "target", class_fields(grp, pc, None, "New Castle County assessment property class"), \
                f"New Castle County class {pc.title()}", {**extra, "_geom": geom}
    elif county == "Kent":
        a, geom = cls.kent(pin)
        if a:
            use = (a.get("PropertyUse") or "").strip()
            grp = kent_group(use)
            extra.update({"owner": " / ".join(x for x in [a.get("OWNERNAME"), a.get("SECONDARYOWNER")] if x),
                          "owner_mailing": ", ".join(str(x).strip() for x in [a.get("MAILINGADDRESS"), a.get("OWNERCITY"),
                                                                             a.get("OWNERSTATE"), a.get("OWNERZIP")] if x),
                          "net_value": a.get("TOTALASSESSMENT") or None, "value_label": "Assessed value (Kent County)",
                          "land_val": a.get("LANDASSESSMENT") or None, "imprvt_val": a.get("IMPROVE") or None,
                          "calc_acre": a.get("DEEDACREAGE") or None,
                          "yr_constr": a.get("YearBuilt") if str(a.get("YearBuilt") or "").isdigit() and int(a["YearBuilt"]) > 1700 else None,
                          "bldg_desc": " · ".join(x for x in [use, a.get("StructureType") or ""] if x)})
            if not grp:
                return None, {}, f"Kent use {use or 'unknown'}", extra
            return "target", class_fields(grp, grp, use, "Kent County assessment property use"), \
                f"Kent County use: {use}", {**extra, "_geom": geom}
    sp = cls.state_parcel(pin)
    if sp:
        geom = sp.get("geometry")
        if sp["properties"].get("ACRES"):
            extra["calc_acre"] = round(float(sp["properties"]["ACRES"]), 3)
    extra["_geom"] = geom
    if county == "Sussex" and geom:
        c = centroid(geom)
        z = cls.sussex_zone(*c) if c else None
        if z:
            zone, zname = z.get("type_"), z.get("new_class")
            extra["land_desc"] = f"Zoning {zone} {(zname or '').title()}".strip()
            grp = sussex_group(zone)
            if grp:
                return "target", class_fields(grp, f"Zoned {zone}", zname, "Sussex County zoning district (no public assessment class)"), \
                    f"Sussex County zoning {zone} ({(zname or '').title()})", extra
            # A residential zone means a residential parcel; only high-density zones (possible apartments)
            # owned by a business stay in for review.
            if not (re.match(r"HR", (zone or "").upper()) and first_party_entity(defendant)):
                return None, {}, f"Sussex zoning {zone}", extra
    if first_party_entity(defendant):
        return "possible", class_fields("", None, None, "No county class found"), \
            "No county class for this parcel; owner is a business entity", extra
    return None, {}, "Residential / unclassified", extra


_PERSONAL = re.compile(r"\bVIN\s*#|\bTAG\s*#|\b(?:VEHICLE|TRAILER|BOAT|VESSEL|EQUIPMENT|INVENTORY|FURNITURE)\b|\b(?:VAN|TRUCK|P/U)\b.*\bLIEN\b", re.I)


def personal_property(row: dict, detail: dict | None = None) -> bool:
    """Sheriffs also auction levied goods (cars, equipment); only real estate belongs on the map."""
    text = " ".join(str(x or "") for x in [row.get("address"), (detail or {}).get("description")])
    return bool(_PERSONAL.search(text)) and not re.search(r"\bparcel\b|\blot\b|\bacres?\b|\bpremises\b", text, re.I)


def run(counties: dict[int, str] | None = None, max_details: int = 400) -> dict:
    counties = counties or COUNTIES
    http = Http(delay=0.2)
    cls = Classifier(http)
    errors: dict[str, str] = {}
    props: list[dict] = []
    seen = 0
    for cid, cname in counties.items():
        cv = CivilViewClient(delay=0.5, user_agent=http.s.headers["User-Agent"])
        try:
            rows = parse_list_all(cv._get(f"/Sales/SalesSearch?countyId={cid}"), cid)
        except Exception as e:  # noqa: BLE001
            errors[cname] = str(e)[:200]
            continue
        seen += len(rows)
        log.info("DE %s: %d open listings", cname, len(rows))
        for r in rows[:max_details]:
            pin = r.get("parcel #") or ""
            if not re.search(r"\d{4}", pin) or re.search(r"SALE\s*#", pin, re.I):
                pin = ""
            d = None
            if not pin:
                try:
                    d = _detail_props(cv, r["cv_id"])
                    pin = d.get("parcel_text") or ""
                except Exception as e:  # noqa: BLE001
                    errors[f"{cname} {r['cv_id']}"] = str(e)[:200]
                    continue
            defendant = r.get("defendant") or (d or {}).get("defendant") or ""
            try:
                cat, cfields, reason, extra = classify(cls, cname, pin, defendant)
            except Exception as e:  # noqa: BLE001
                errors[f"{cname} parcel {pin}"] = str(e)[:200]
                cat, cfields, reason, extra = (("possible", class_fields("", None, None, "Lookup failed"),
                                                "Parcel lookup failed; owner is a business entity", {})
                                               if first_party_entity(defendant) else (None, {}, "", {}))
            if cat is None:
                continue
            if d is None:
                try:
                    d = _detail_props(cv, r["cv_id"])
                except Exception as e:  # noqa: BLE001
                    errors[f"{cname} {r.get('sheriff #') or r['cv_id']}"] = str(e)[:200]
                    continue
            if personal_property(r, d):
                continue
            street, city, zip_ = split_de_address(r.get("address") or d.get("address_detail") or "")
            sid = r.get("sheriff #") or r["cv_id"]
            geom = extra.pop("_geom", None)
            p = {
                "property_id": f"de:{cid}:{sid}", "state": "DE", "category": cat, "category_reason": reason, **cfields,
                "county": cname, "muni": city.title() if city else cname, "street": street, "city": city, "zip": zip_,
                "sale_date": parse_date(r.get("sales date") or r.get("sale date")) or d.get("sale_date_detail"),
                "sheriff_number": sid, "cv_id": r["cv_id"], "county_id": cid, "parcel_id": pin,
                "detail_url": CivilViewClient.detail_url(r["cv_id"]),
                "list_url": f"https://salesweb.civilview.com/Sales/SalesSearch?countyId={cid}",
                "source": f"{cname} County Sheriff (CivilView)",
            }
            p.update({k: v for k, v in d.items() if k not in ("address_detail", "street_d", "sale_date_detail", "township", "parcel_text")
                      and v not in (None, "", [])})
            if not p.get("judgment"):          # Delaware listings rarely post the judgment; 0 means "not given"
                p.pop("judgment", None)
            p.update({k: v for k, v in extra.items() if v not in (None, "", [])})
            if re.search(r"county|tax|sewer|monition", p.get("plaintiff") or "", re.I) and not re.search(r"bank|mortgage|trust|loan|credit", p.get("plaintiff") or "", re.I):
                p["sale_kind"] = "Tax / county lien sale"
            if geom:
                c = centroid(geom)
                if c:
                    p["lat"], p["lon"], p["geo_source"] = round(c[0], 6), round(c[1], 6), "parcel"
                g = slim_geometry(geom)
                if g:
                    p["parcel_geom"] = g
            props.append(p)
    return {"properties": props, "seen": seen, "errors": errors}

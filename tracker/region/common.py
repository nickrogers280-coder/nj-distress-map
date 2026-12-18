"""Helpers shared by the out-of-state readers."""
from __future__ import annotations

import logging
import re
import time

import requests
import requests.adapters

log = logging.getLogger(__name__)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

CLASS_LABELS = {"4A": "Commercial", "4B": "Industrial", "4C": "Apartments (5+ units)"}

ENTITY = re.compile(r"\b(LLC|L\.L\.C|INC|CORP|CORPORATION|COMPANY|CO\.|LP|L\.P|LLP|PARTNERS|PARTNERSHIP|ASSOCIATES|"
                    r"HOLDINGS?|PROPERTIES|REALTY|TRUST|ENTERPRISES|GROUP|VENTURES|DEVELOPMENT|MANAGEMENT|INVESTMENTS?)\b", re.I)

SUFFIX = {"STREET": "ST", "AVENUE": "AVE", "AV": "AVE", "ROAD": "RD", "DRIVE": "DR", "LANE": "LN", "PLACE": "PL",
          "BOULEVARD": "BLVD", "COURT": "CT", "TERRACE": "TER", "HIGHWAY": "HWY", "TURNPIKE": "TPKE",
          "PARKWAY": "PKWY", "CIRCLE": "CIR", "SQUARE": "SQ", "EXTENSION": "EXT", "HEIGHTS": "HTS",
          "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W", "POINT": "PT", "TRAIL": "TRL", "PIKE": "PIKE",
          "MOUNT": "MT", "SAINT": "ST", "CROSSING": "XING", "ROUTE": "RTE", "HILL": "HL"}


def is_entity(name: str | None) -> bool:
    return bool(ENTITY.search(name or ""))


def norm_street(s: str | None) -> str:
    """'56 Vine Street' -> '56 VINE ST' (assessor style)."""
    s = re.sub(r"[^A-Z0-9 ]", " ", (s or "").upper())
    words = [SUFFIX.get(w, w) for w in s.split()]
    return " ".join(words)


def money(text) -> float | None:
    if text is None:
        return None
    m = re.search(r"\$?\s*([\d,]+(?:\.\d+)?)", str(text))
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


class LegacyTLS(requests.adapters.HTTPAdapter):
    """For older court servers that only offer RSA key exchange (e.g. CT Judicial's AES256-SHA256)."""
    @staticmethod
    def _ctx():
        import ssl
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT:AES256-SHA256:AES128-SHA256:@SECLEVEL=0")
        return ctx

    def init_poolmanager(self, *a, **k):
        k["ssl_context"] = self._ctx()
        return super().init_poolmanager(*a, **k)

    def proxy_manager_for(self, proxy, **k):
        k["ssl_context"] = self._ctx()
        return super().proxy_manager_for(proxy, **k)


def _aia_bundle(host: str) -> str | None:
    """Some county servers send their certificate without the intermediate CA. Fetch that intermediate from the
    URL the certificate itself names (Authority Information Access), add it to the normal trust store and
    return the path of that bundle. Verification still happens against trusted roots."""
    import ssl, tempfile, certifi
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding
    from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID
    try:
        cert = x509.load_pem_x509_certificate(ssl.get_server_certificate((host, 443), timeout=20).encode())
        pems = []
        for _ in range(4):                     # walk up the chain: each certificate names where its issuer lives
            if cert.issuer == cert.subject:
                break
            try:
                aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
            except x509.ExtensionNotFound:
                break
            urls = [a.access_location.value for a in aia if a.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
            if not urls:
                break
            raw = requests.get(urls[0], timeout=20).content
            try:
                cert = x509.load_der_x509_certificate(raw)
            except ValueError:
                cert = x509.load_pem_x509_certificate(raw)
            pems.append(cert.public_bytes(Encoding.PEM).decode())
        if not pems:
            return None
        f = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False)
        f.write(open(certifi.where()).read() + "\n" + "\n".join(pems))
        f.close()
        log.info("Added intermediate certificate for %s", host)
        return f.name
    except Exception as e:  # noqa: BLE001
        log.warning("No intermediate certificate found for %s: %s", host, e)
        return None


class Http:
    def __init__(self, delay: float = 0.5, timeout: int = 40, legacy_hosts: tuple = ("https://sso.eservices.jud.ct.gov",)):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        for h in legacy_hosts:
            self.s.mount(h, LegacyTLS())
        self.delay, self.timeout, self._last = delay, timeout, 0.0
        self._bundles: dict[str, str | None] = {}

    def get(self, url, **kw):
        for attempt in range(3):
            wait = self.delay - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            try:
                r = self.s.get(url, timeout=self.timeout, **kw)
                self._last = time.monotonic()
                r.raise_for_status()
                return r
            except requests.exceptions.SSLError as e:
                self._last = time.monotonic()
                host = requests.utils.urlparse(url).hostname
                if "CERTIFICATE_VERIFY_FAILED" in str(e) and "verify" not in kw and host not in self._bundles:
                    self._bundles[host] = _aia_bundle(host)
                if self._bundles.get(host) and "verify" not in kw:
                    kw["verify"] = self._bundles[host]
                    continue
                if attempt == 2:
                    raise
                time.sleep(2 ** (attempt + 1))
            except requests.RequestException as e:
                self._last = time.monotonic()
                if attempt == 2:
                    raise
                log.warning("GET %s failed (%s); retrying", url, e)
                time.sleep(2 ** (attempt + 1))

    def json(self, url, **kw):
        return self.get(url, **kw).json()


def arcgis_query(http: Http, url: str, where: str, fields: str = "*", geometry: bool = False, n: int = 50) -> list[dict]:
    params = {"where": where, "outFields": fields, "returnGeometry": "true" if geometry else "false",
              "f": "geojson" if geometry else "json"}
    if n:
        params["resultRecordCount"] = n
    if geometry:
        params["outSR"] = "4326"
    d = http.json(url, params=params)
    if "error" in d:
        raise RuntimeError(f"ArcGIS error: {d['error']}")
    if geometry:
        return d.get("features", [])
    return [f["attributes"] for f in d.get("features", [])]


def _round_geom(g, nd=6):
    if isinstance(g, (list, tuple)):
        if g and isinstance(g[0], (int, float)):
            return [round(g[0], nd), round(g[1], nd)]
        return [_round_geom(x, nd) for x in g]
    return g


def slim_geometry(geom: dict | None, max_points: int = 400) -> dict | None:
    """GeoJSON geometry with rounded coordinates; dropped when too detailed to embed."""
    if not geom or not geom.get("coordinates"):
        return None
    flat = str(geom["coordinates"]).count("[")
    if flat > max_points * 2:
        return None
    return {"type": geom["type"], "coordinates": _round_geom(geom["coordinates"])}


def centroid(geom: dict | None) -> tuple[float, float] | None:
    """Rough centroid (vertex average of the outer ring) as (lat, lon)."""
    if not geom:
        return None
    c = geom.get("coordinates")
    try:
        ring = c[0][0] if geom["type"] == "MultiPolygon" else c[0] if geom["type"] == "Polygon" else [c]
        xs = [p[0] for p in ring]; ys = [p[1] for p in ring]
        return sum(ys) / len(ys), sum(xs) / len(xs)
    except (TypeError, IndexError, KeyError, ZeroDivisionError):
        return None


STATE_BOX = {"MA": (41.2, 42.9, -73.6, -69.9), "CT": (40.9, 42.1, -73.8, -71.7), "PA": (39.7, 42.3, -80.6, -74.6), "NY": (40.4, 45.1, -79.8, -71.8),
             "NJ": (38.8, 41.4, -75.7, -73.8), "DE": (38.4, 39.9, -75.8, -75.0), "MD": (37.8, 39.8, -79.6, -75.0)}


def geocode(http: Http, street: str, city: str, state: str, zip_code: str = "") -> tuple[float, float] | None:
    """US Census geocoder (free, no key); only accepts a point inside the state."""
    if not street:
        return None
    addr = ", ".join(x for x in (street, city, f"{state} {zip_code}".strip()) if x)
    try:
        d = http.json("https://geocoding.geo.census.gov/geocoder/locations/onelineaddress",
                      params={"address": addr, "benchmark": "Public_AR_Current", "format": "json"})
        m = d.get("result", {}).get("addressMatches", [])
        if not m:
            return None
        lat, lon = float(m[0]["coordinates"]["y"]), float(m[0]["coordinates"]["x"])
        b = STATE_BOX.get(state)
        if b and not (b[0] <= lat <= b[1] and b[2] <= lon <= b[3]):
            return None
        return round(lat, 6), round(lon, 6)
    except Exception as e:  # noqa: BLE001
        log.warning("Geocode failed for %s: %s", addr, e)
        return None


def county_at(http: Http, lat: float, lon: float) -> str | None:
    """County name for a point (US Census geographies lookup)."""
    try:
        d = http.json("https://geocoding.geo.census.gov/geocoder/geographies/coordinates",
                      params={"x": lon, "y": lat, "benchmark": "Public_AR_Current", "vintage": "Current_Current",
                              "layers": "Counties", "format": "json"})
        c = d["result"]["geographies"].get("Counties") or []
        return c[0]["BASENAME"] if c else None
    except Exception as e:  # noqa: BLE001
        log.warning("County lookup failed for %s,%s: %s", lat, lon, e)
        return None


def first_party_entity(defendant: str | None) -> bool:
    """True when the first-named defendant (the owner) is a business entity. Co-defendants such as the
    United States, a solar lender or a tax-parcel caption don't count; estates and heirs don't either."""
    d = re.sub(r"\bAND\s+TAX\s+PARCEL.*$", "", defendant or "", flags=re.I)
    d = re.sub(r"^\s*(THE\s+)?SECRETARY OF HOUSING.*?(?=;|&|\bAND\b|$)", "", d, flags=re.I)
    first = re.split(r";|&|\bAND\b|,(?!\s*(?:L\.?L\.?C|INC|L\.?P\b|CORP|LTD))", d, flags=re.I)[0]
    if re.search(r"personal representative|administrat|executor|executrix|heir|estate of|unknown", d, re.I) and not re.search(r"\b(LLC|INC|CORP|L\.?P\.?)\b.*?\b(BY|AS)\b", first, re.I):
        return False
    first = re.sub(r"\s+(?:T/?D/?B/?A|D/?B/?A|A/?K/?A)\b.*$", "", first, flags=re.I)
    if re.search(r"SECRETARY OF HOUSING|UNITED STATES|COMMONWEALTH OF", first, re.I):
        return False
    return is_entity(first) or bool(re.search(r"\bL\.\s?L\.\s?C\b", first, re.I))

"""Massachusetts: foreclosure notices of sale and auction calendars.

Massachusetts forecloses without a court case (power of sale). Steps:
  1. Servicemembers (SCRA) complaint in Land Court - individuals only; MassCourts has a captcha.
  2. Notice of mortgagee's sale published once a week for 3 weeks in a local newspaper (and mailed).
  3. Public auction on the premises by a licensed auctioneer (often postponed by public proclamation).
  4. Foreclosure deed + affidavit recorded at the Registry of Deeds.

Sources read here:
  * Mass Public Notices (Massachusetts Newspaper Publishers Association): every "mortgagee's sale"
    notice statewide. The search results show the first lines of each notice (newspaper, date,
    borrower, lender, often the premises). The full text sits behind a robot check, so it isn't read.
  * Harmon Law Offices' public auction calendar (date, address, auctioneer, status, deposit).
Property class, owner and value come from MassGIS statewide assessor parcels (DOR use codes).
"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

from .common import Http, arcgis_query, county_at, is_entity, norm_street
from .ma_parcels import FIELDS, PARCELS, MAParcels, OwnerIndex, apply, ma_group

log = logging.getLogger(__name__)

MPN = "https://www.masspublicnotices.org/"
HARMON = "https://www.harmonlawoffices.com/view-all-auctions"
MA_COUNTY = {}  # filled from parcels (MassGIS has no county field); county = registry district instead


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("\xa0", " ")).strip(" ,.;")


def parse_snippet(text: str) -> dict:
    t = _clean(text).replace("’", "'")
    out = {}
    m = re.search(r"given by (.+?)\s+to\s+(.+?)(?:,\s*(?:dated|recorded|as mortgagee|as nominee)|\s+dated\b|\.\.\.|$)", t, re.I)
    if m:
        out["mortgagor"], out["lender"] = _clean(m.group(1)), _clean(m.group(2))
    m = re.search(r"Premises:\s*(\d[^,]{3,60},\s*[A-Za-z .'-]{3,30})", t) or \
        re.search(r"(?:known as|located at|numbered|situated at)\s+(\d+[A-Za-z]?(?:-\d+)?\s+[^,]{3,50},\s*[A-Za-z .'-]{3,30})", t, re.I)
    if m:
        out["premises"] = _clean(re.sub(r",?\s*(?:MA|Massachusetts)\b.*$", "", m.group(1)))
    m = re.search(r"recorded (?:with|in) (?:the )?(.+?Registry of Deeds|.+?Registry District)", t, re.I)
    if m:
        out["registry"] = _clean(m.group(1))
    return out


def fetch_notices(days: int = 14, max_pages: int = 40) -> list[dict]:
    """Search Mass Public Notices for mortgagee's sale notices; returns result rows (no full text)."""
    from playwright.sync_api import sync_playwright
    rows: dict[str, dict] = {}
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
        p = ctx.new_page()
        p.goto(MPN, wait_until="networkidle", timeout=90000)
        p.locator("input[id$='txtSearch']").first.fill("mortgagee's sale")
        p.locator("input[id$='btnGo']").first.click()
        p.wait_for_load_state("networkidle", timeout=90000)
        try:
            p.wait_for_selector("input[id$='hdnPKValue']", state="attached", timeout=45000)
        except Exception:  # noqa: BLE001
            log.warning("MA notices: no results rendered (page length %d)", len(p.content()))
        try:
            sel = p.locator("select[name$='ddlPerPage']").first
            if sel.count():
                sel.select_option("50")
                p.wait_for_load_state("networkidle", timeout=90000)
        except Exception:  # noqa: BLE001
            pass
        for page in range(max_pages):
            new = [r for r in parse_results(p.content()) if r["id"] not in rows]
            for r in new:
                rows[r["id"]] = r
            if not new:
                break                      # the page didn't advance
            nxt = p.locator("input[id$='btnNext']:not([disabled])").first
            if not nxt.count():
                break
            try:
                nxt.click()
                p.wait_for_load_state("networkidle", timeout=90000)
                p.wait_for_timeout(1500)
            except Exception:  # noqa: BLE001
                break
        b.close()
    log.info("MA: %d mortgagee's sale notices", len(rows))
    return list(rows.values())


def parse_results(html: str) -> list[dict]:
    out = []
    for m in re.finditer(r"hdnPKValue\"[^>]*value=\"(\d+)\".*?<strong>(.*?)</strong><br>\s*([A-Za-z]+, [A-Za-z]+ \d{1,2}, \d{4})"
                         r".*?<td colspan=\"3\"[^>]*>(.*?)</td>", html, re.S):
        nid, pub, when, snip = m.groups()
        text = re.sub(r"<[^>]+>", " ", snip).replace("&nbsp;", " ").replace("&amp;", "&").replace("&#39;", "'")
        text = re.sub(r"click 'view' to open the full text\.?", "", text)
        try:
            d = datetime.strptime(when, "%A, %B %d, %Y").date().isoformat()
        except ValueError:
            d = None
        out.append({"id": nid, "publication": _clean(re.sub(r"<[^>]+>", "", pub)).replace("&amp;", "&"), "published": d,
                    "snippet": _clean(text)})
    return out


def fetch_harmon() -> list[dict]:
    from playwright.sync_api import sync_playwright
    out = []
    with sync_playwright() as pw:
        b = pw.chromium.launch(headless=True)
        p = b.new_page()
        p.goto(HARMON, wait_until="networkidle", timeout=90000)
        try:
            p.wait_for_selector("table tbody tr td", timeout=45000)
        except Exception:  # noqa: BLE001
            log.warning("Harmon: table did not render (page length %d)", len(p.content()))
        p.wait_for_timeout(2000)
        try:
            p.select_option("select[name$='length']", "100", timeout=3000)
            p.wait_for_timeout(1500)
        except Exception:  # noqa: BLE001
            pass
        for _ in range(60):
            rows = p.evaluate("""() => [...document.querySelectorAll('table tbody tr')].map(tr =>
                [...tr.querySelectorAll('td')].map(td => td.innerText.trim()).concat([(tr.querySelector('a[href*="/auction/"]')||{}).href||'']))""")
            out += [r for r in rows if len(r) >= 6]
            nxt = p.locator(".paginate_button.next:not(.disabled)").first
            if not nxt.count():
                break
            nxt.click()
            p.wait_for_timeout(800)
        b.close()
    seen, res = set(), []
    for r in out:
        key = tuple(r[:3])
        if key in seen:
            continue
        seen.add(key)
        when, addr, st = r[0], r[1], r[2]
        auctioneer, status, deposit = (r[3], r[4], r[5]) if len(r) >= 7 else ("", r[3], r[4])
        if st.strip().upper() != "MA":
            continue
        m = re.match(r"\w+, (\w+ \d{1,2}, \d{4})(?: at ([\d:]+ [AP]M))?", when)
        res.append({"sale_date": datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat() if m else None,
                    "sale_time": m.group(2) if m else None, "address": addr.replace("|", ","), "auctioneer": auctioneer,
                    "status": status, "deposit": deposit, "url": r[-1]})
    log.info("MA: %d Harmon auctions in MA (of %d rows read)", len(res), len(out))
    return res


_SUFFIX = {"STREET", "ST", "AVENUE", "AVE", "ROAD", "RD", "DRIVE", "DR", "LANE", "LN", "WAY", "PLACE", "PL", "COURT", "CT",
           "CIRCLE", "CIR", "TERRACE", "TER", "BOULEVARD", "BLVD", "HIGHWAY", "HWY", "PARKWAY", "PKWY", "TURNPIKE", "TPKE",
           "SQUARE", "SQ", "PATH", "ROW", "PIKE", "TRAIL", "EXTENSION", "EXT"}


def split_ma(addr: str) -> tuple[str, str]:
    """'39 Grant Avenue, Unit 39, The 39-41 Grant Avenue Condominium Belmont' -> ('39 Grant Avenue', 'Belmont');
    '6 State Street Wilmington' -> ('6 State Street', 'Wilmington')."""
    parts = [x.strip() for x in addr.split(",") if x.strip()]
    if not parts:
        return addr, ""
    if len(parts) > 1:
        street, last = parts[0], parts[-1]
        last = re.sub(r"^.*\b(?:Condominium|Condominiums|Building \S+|Unit \S+)\s+", "", last, flags=re.I)
        return street, last.strip()
    words = parts[0].split()
    cut = max((i for i, w in enumerate(words[:-1]) if w.upper().rstrip(".") in _SUFFIX), default=None)
    if cut is None:
        return parts[0], ""
    return " ".join(words[:cut + 1]), " ".join(words[cut + 1:])


def owner_parcels(http: Http, owner: str) -> list[tuple[dict, dict]]:
    """Commercial parcels a business owns, by MassGIS owner name."""
    name = re.sub(r"[^A-Z0-9 &]", " ", owner.upper())
    name = re.sub(r"\s+", " ", re.sub(r"\b(LLC|L L C|INC|CORP|CORPORATION|LP|LTD|CO|COMPANY|TRUST|TRUSTEE|TRUSTEES)\b", " ", name)).strip()
    if len(name) < 5:
        return []
    safe = name.replace("'", "''")
    try:
        feats = arcgis_query(http, PARCELS, f"OWNER1 LIKE '{safe}%'", FIELDS, geometry=True, n=20)
    except Exception as e:  # noqa: BLE001
        log.warning("MA owner lookup failed for %s: %s", owner, e)
        return []
    return [(f["properties"], f.get("geometry")) for f in feats if ma_group(f["properties"].get("USE_CODE"))[0]]


def run(days: int = 14) -> dict:
    http = Http(delay=0.2, timeout=60)
    parcels = MAParcels(http)
    import os
    owners = OwnerIndex(os.path.join(os.path.dirname(__file__), "..", "..", "data", "ma_owner_index.json.gz"), Http(delay=0.1, timeout=120))
    errors: dict[str, str] = {}
    props: list[dict] = []
    harmon = []
    for attempt in range(2):
        try:
            harmon = fetch_harmon()
        except Exception as e:  # noqa: BLE001
            errors["Harmon auction calendar"] = str(e)[:200]
        if harmon:
            errors.pop("Harmon auction calendar", None)
            break
    by_addr = {}
    for h in harmon:
        st, town = split_ma(h["address"])
        by_addr[(norm_street(st), town.upper())] = h
    notices = []
    for attempt in range(2):
        try:
            notices = fetch_notices(days=days)
        except Exception as e:  # noqa: BLE001
            errors["Mass Public Notices"] = str(e)[:200]
        if notices:
            errors.pop("Mass Public Notices", None)
            break
    if not notices and "Mass Public Notices" not in errors:
        errors["Mass Public Notices"] = "search returned no notices"
    today = date.today().isoformat()
    seen_keys = set()
    owner_lookups = [0]

    def add(street, town, a, geom, base):
        grp, native = ma_group(a.get("USE_CODE"), a.get("UNITS")) if a else (None, None)
        key = (a or {}).get("LOC_ID") or f"{norm_street(street)}|{town.upper()}"
        if key in seen_keys:
            return
        seen_keys.add(key)
        h = by_addr.get((norm_street(street), town.upper()))
        p = {"state": "MA", "street": street.title() if street.isupper() else street, "city": town.upper(), "muni": town.title(),
             "county": town.title(), **base}
        if a:
            apply(p, a, geom)
            p["street"] = (a.get("SITE_ADDR") or street).title()
            p["category"], p["category_reason"] = "target", "Massachusetts DOR property type " + (p.get("class_label") or "")
        if h:
            p.update({"sale_date": h["sale_date"], "sale_time": h["sale_time"], "latest_status": h["status"] or "Scheduled",
                      "attorney": h["auctioneer"], "attorney_role": "Auctioneer", "deposit": _money(h["deposit"]),
                      "detail_url": h["url"] or HARMON})
            p["status_history"] = p.get("status_history", []) + [[h["status"] or "Scheduled", h["sale_date"]]]
        p["property_id"] = "ma:" + key
        props.append(p)

    for n in notices:
        s = parse_snippet(n["snippet"])
        base = {"category": "possible", "category_reason": "Notice of mortgagee's sale; property type not confirmed",
                "pa_group": "", "plaintiff": s.get("lender"), "defendant": s.get("mortgagor"),
                "latest_status": "Notice of sale published", "status_history": [["Notice of mortgagee's sale published", n["published"]]],
                "notice_published": n["published"], "newspaper": n["publication"], "registry": s.get("registry"),
                "description": n["snippet"][:600], "detail_url": f"{MPN}Details.aspx?ID={n['id']}",
                "source": f"Notice of mortgagee's sale, {n['publication']} ({n['published']})", "sheriff_number": n["id"]}
        if s.get("premises"):
            street, town = [x.strip() for x in s["premises"].rsplit(",", 1)]
            a, geom = parcels.lookup(street, town)
            if a and ma_group(a.get("USE_CODE"), a.get("UNITS"))[0]:
                add(street, town, a, geom, base)
            elif not a and is_entity(s.get("mortgagor")):
                add(street, town, None, None, base)
            continue
        if is_entity(s.get("mortgagor")):
            # No address in the visible notice text: find the commercial parcels the borrower owns.
            hits = owners.find(s["mortgagor"])
            if hits:
                try:
                    feats = owners.features([h[0] for h in hits[:8]])
                except Exception as e:  # noqa: BLE001
                    errors["MassGIS parcel fetch"] = str(e)[:200]
                    feats = []
                for f in feats:
                    a = f["properties"]
                    add(a.get("SITE_ADDR") or "", (a.get("CITY") or "").title(), a, f.get("geometry"),
                        {**base, "category_reason": "Commercial parcel owned by the borrower named in the notice"})
                if feats:
                    continue
            # Not found: list it for review with the borrower and lender; the full notice gives the premises.
            # A notice runs three weeks: one listing per borrower and lender.
            nkey = re.sub(r"\W+", "", (s["mortgagor"] + "|" + (s.get("lender") or "")).lower())[:80]
            if nkey in seen_keys:
                continue
            seen_keys.add(nkey)
            props.append({**base, "state": "MA", "property_id": f"ma:notice:{nkey}",
                          "street": f"Borrower: {s['mortgagor']}", "city": "", "muni": "",
                          "county": (re.match(r"(?:the\s+)?([A-Z][a-z]+(?: [A-Z][a-z]+)?) (?:County|District)", s.get("registry") or "") or [None, ""])[1],
                          "category_reason": "Business borrower; address is in the full notice (open the notice link)"})
    # Harmon auctions with no notice found in the search window.
    for (st, town), h in by_addr.items():
        if (h["sale_date"] or "") < today or re.search(r"cancel", h["status"] or "", re.I):
            continue
        a, geom = parcels.lookup(st, town)
        if a and ma_group(a.get("USE_CODE"), a.get("UNITS"))[0]:
            add(st, town, a, geom, {"category": "target", "pa_group": "", "latest_status": h["status"] or "Scheduled",
                                    "status_history": [], "source": "Harmon Law Offices auction calendar",
                                    "detail_url": h["url"] or HARMON})
    counties: dict[str, str] = {}
    for p in props:
        town = p.get("muni") or ""
        if town not in counties and p.get("lat") is not None:
            counties[town] = county_at(http, p["lat"], p["lon"]) or town
        if town:
            p["county"] = counties.get(town, town)
    return {"properties": props, "seen": len(notices) + len(harmon), "errors": errors}


def _money(s):
    m = re.search(r"[\d,]+(?:\.\d\d)?", s or "")
    return float(m.group(0).replace(",", "")) if m else None

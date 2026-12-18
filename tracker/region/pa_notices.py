"""Sheriff sale notices posted as PDFs on a county's own website (Lackawanna, Mifflin).

Pennsylvania sheriff notices follow the same legal pattern, whichever county writes them:
  "By virtue of a Writ of Execution ... No. 664-Civil-2026 - NBT Bank vs. Michael Cron, owner of property
   situate in the City of Scranton ... being: 1813 Ash Street, Scranton, PA 18510.
   Assessed Map#: 15707-010-009  Assessed Value figure: $109,000
   Improvements thereon: Residential Dwelling  ...  Sheriff to collect: $35,485.77"
or "... having thereon erected a residential dwelling ... PROPERTY ADDRESS: 405 Spring Street, Lewistown,
   PA 17044  UPI / TAX PARCEL NUMBER: ... Seized and taken into execution to be sold as the property of
   KRISTEN L GEARHART in suit of FREEDOM MORTGAGE CORPORATION."

The sheriff's own description of the improvements is the class: commercial, industrial and apartment
buildings are kept; dwellings and vacant land are dropped; anything undescribed is kept for review when
the owner is a business.
"""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from datetime import datetime
from urllib.parse import urljoin

from .common import Http, first_party_entity, geocode, money
from .pa import pa_class_fields

log = logging.getLogger(__name__)

_COMM = re.compile(r"commercial|store|retail|office|restaurant|tavern|bar\b|hotel|motel|warehouse|garage|service station|"
                   r"gas station|shopping|mixed|business|professional|church", re.I)
_IND = re.compile(r"industrial|manufactur|factory|plant\b|mill\b", re.I)
_APT = re.compile(r"apartment|multi[- ]?family|(\b([5-9]|\d{2,})[- ]unit)", re.I)
_RES = re.compile(r"residential|dwelling|single family|mobile home|manufactured home|house|duplex|townhouse|condominium unit|vacant land|unimproved", re.I)
_MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"


def improvements(text: str) -> str:
    m = re.search(r"Improvements? thereon:?\s*([^\n]+)", text, re.I) or \
        re.search(r"having (?:thereon )?erected (?:there ?on )?(?:a |an )?([^,.;]+?)(?: and other| known|,|\.|;)", text, re.I)
    return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""


def classify(impr: str, owner: str) -> tuple[str | None, str]:
    """-> (group or '' for review or None to drop, reason)."""
    s = impr or ""
    if re.search(r"mixed[- ]use", s, re.I):
        return "Commercial", f"Sheriff's notice: improvements {s}"
    if _IND.search(s):
        return "Industrial", f"Sheriff's notice: improvements {s}"
    if _APT.search(s):
        return "Apartments", f"Sheriff's notice: improvements {s}"
    if _COMM.search(s) and not re.search(r"church", s, re.I):
        return "Commercial", f"Sheriff's notice: improvements {s}"
    if _RES.search(s) or re.search(r"church", s, re.I):
        return None, s
    if first_party_entity(owner):
        return "", "Notice doesn't describe the building; owner is a business entity"
    return None, s


def parse_notice(text: str) -> dict:
    t = re.sub(r"[ \t]+", " ", text)
    flat = re.sub(r"\s*\n\s*", " ", t)
    d: dict = {"improvements": improvements(t)}
    m = (re.search(r"PROPERTY ADDRESS:\s*(.+?PA\.?\s*\d{5})", flat, re.I)
         or re.search(r"\b(?:being|known as|commonly known as|street address of)(?: and numbered as)?:?\s*(\d[^;]{3,120}?PA\.?,?\s*\d{5})", flat, re.I))
    d["address"] = m.group(1).strip() if m else ""
    m = re.search(r"(?:UPI ?/ ?TAX PARCEL NUMBER|Assessed Map ?#|Property ID ?#|Tax ID ?#|Parcel (?:No\.?|#|ID)|PARCEL I|Map #)\s*:?\s*([0-9][0-9A-Za-z.\- ,]{3,30})", flat, re.I)
    d["parcel"] = re.split(r"\s+(?:A/K/A|Seized|Assessed|Improvements|Front|Being)\b", m.group(1), flags=re.I)[0].strip(" ,") if m else ""
    m = re.search(r"property of (.+?) in suit of (.+?)\.", flat, re.I)
    if m:
        d["owner"], d["plaintiff"] = m.group(1).strip(), m.group(2).strip()
    else:
        m = re.search(r"No\.?\s*[^,]*?,?\s*[-–]?\s*(.+?)\s+(?:vs?\.|v\.)\s+(.+?),?\s+(?:owner|Defendant)", flat, re.I)
        if m:
            d["plaintiff"], d["owner"] = m.group(1).strip(" -,"), m.group(2).strip(" ,")
    m = re.search(r"No\.?\s*(\d{4}-CV-\d+|[0-9]{1,6}[-\s](?:Civil[-\s])?\d{2,4}(?:-\w+)?|\d{4}-\d{3,6}|\d{2}\s*CV\s*\d+)", flat, re.I)
    d["docket"] = m.group(1).strip() if m else ""
    m = re.search(r"(?:Sheriff to collect|Judgment Amount|Judgment)\s*:?\s*\$\s*([\d,]+\.\d\d)", flat, re.I)
    d["debt"] = money(m.group(1)) if m else None
    m = re.search(r"Assessed Value figure:\s*\$([\d,\.]+)", flat, re.I)
    d["assessed"] = money(m.group(1)) if m else None
    m = re.search(rf"({_MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})", flat, re.I)
    d["sale_date"] = datetime.strptime(f"{m.group(1).title()} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat() if m else None
    if d.get("owner"):
        d["owner"] = re.split(r"\.\s+(?=[A-Z])", d["owner"])[0].strip()
    d["parcel"] = re.split(r"\s+PARCEL\b", d.get("parcel", ""), flags=re.I)[0].strip()
    return d


def split_sales(text: str) -> list[str]:
    parts = re.split(r"\n\s*SALE\s+\d+\s*\n", text)
    return parts[1:] if len(parts) > 1 else [text]


def pdf_text(http: Http, url: str) -> str:
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(http.get(url).content)
        f.flush()
        return subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=120).stdout


# ---- county sources -------------------------------------------------------------------------------------

LACKAWANNA = "https://www.lackawannacounty.org/government/elected_officials/sheriff/sheriff_sales.php"
MIFFLIN = "https://www.mifflincountypa.gov/sheriff/sheriff-sale-listings"


def lackawanna(http: Http) -> list[dict]:
    """Newest full advertisement ('Sheriff Sale <Month d yyyy>.pdf'), not the results lists."""
    html = http.get(LACKAWANNA).text
    best = None
    for href in re.findall(r'href="([^"]+\.pdf[^"]*)"', html, re.I):
        name = href.split("/")[-1].split("?")[0]
        if not re.search(r"SHERIFF SALE", name, re.I) or re.search(r"LIST|COST|RESULT|FINAL", name, re.I):
            continue
        m = re.search(rf"({_MONTHS})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})", name.replace("%20", " "), re.I)
        if not m:
            continue
        d = datetime.strptime(f"{m.group(1).title()} {m.group(2)} {m.group(3)}", "%B %d %Y").date()
        if best is None or d > best[0]:
            best = (d, urljoin(LACKAWANNA, href.replace(" ", "%20")))
    if not best or (datetime.now().date() - best[0]).days > 7:
        return []                     # nothing advertised for an upcoming sale yet
    text = pdf_text(http, best[1])
    out = []
    for i, chunk in enumerate(split_sales(text), 1):
        d = parse_notice(chunk)
        d.update({"sale_date": best[0].isoformat(), "sale_no": str(i), "url": best[1]})
        out.append(d)
    return out


def mifflin(http: Http) -> list[dict]:
    html = http.get(MIFFLIN).text
    out = []
    for m in re.finditer(r'href="(/getmedia/[^"]+)"[^>]*>\s*([^<]*?\d+-20\d\d)\s*<', html):
        url = urljoin(MIFFLIN, m.group(1))
        try:
            d = parse_notice(pdf_text(http, url))
        except Exception as e:  # noqa: BLE001
            log.warning("Mifflin notice %s: %s", url, e)
            continue
        # The listing page carries postponements: "Date: Postponed until Wednesday, February 17, 2027".
        after = html[m.end(): m.end() + 400]
        pm = re.search(rf"Postponed\s+until\s+\w+,\s+({_MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})", after, re.I)
        if pm:
            d["sale_date"] = datetime.strptime(f"{pm.group(1).title()} {pm.group(2)} {pm.group(3)}", "%B %d %Y").date().isoformat()
            d["status"] = "Postponed"
        d.update({"sale_no": m.group(2).strip(), "url": url})
        out.append(d)
    return out


SOURCES = {"Lackawanna": (lackawanna, LACKAWANNA), "Mifflin": (mifflin, MIFFLIN)}


def run(counties: list[str] | None = None) -> dict:
    http = Http(delay=0.3)
    props, errors, seen = [], {}, 0
    today = datetime.now().date().isoformat()
    for county in counties or list(SOURCES):
        fn, page = SOURCES[county]
        try:
            notices = fn(http)
        except Exception as e:  # noqa: BLE001
            errors[county] = str(e)[:200]
            continue
        for d in notices:
            seen += 1
            if d.get("sale_date") and d["sale_date"] < today:
                continue
            grp, reason = classify(d.get("improvements", ""), d.get("owner", ""))
            if grp is None:
                continue
            addr = d.get("address", "")
            am = re.match(r"(.+?)[,.]\s*([A-Za-z .]+?),?\s*PA\.?,?\s*(\d{5})", addr)
            street, city, zip_ = (am.group(1), am.group(2), am.group(3)) if am else (addr, "", "")
            p = {"property_id": f"pa:{county.lower()}:{d.get('docket') or d.get('sale_no')}", "state": "PA", "county": county,
                 "category": "target" if grp else "possible", "category_reason": reason,
                 **pa_class_fields(grp, grp or None, d.get("improvements") or None, "Sheriff's notice (description of improvements)"),
                 "street": street.strip().title(), "city": city.strip().upper(), "muni": city.strip().title(), "zip": zip_,
                 "sale_date": d.get("sale_date"), "latest_status": d.get("status", "Scheduled"),
                 "status_history": [[d.get("status", "Scheduled"), d.get("sale_date")]],
                 "defendant": d.get("owner"), "plaintiff": d.get("plaintiff"), "docket": d.get("docket"),
                 "judgment": d.get("debt"), "net_value": d.get("assessed"),
                 "value_label": "Assessed value (sheriff's notice)" if d.get("assessed") else None,
                 "parcel_id": d.get("parcel"), "sheriff_number": d.get("sale_no"), "detail_url": d.get("url"),
                 "list_url": page, "source": f"{county} County Sheriff (sale notices on the county website)"}
            try:
                g = geocode(http, street, city, "PA") if street else None
                if g:
                    p["lat"], p["lon"], p["geo_source"] = round(g[0], 6), round(g[1], 6), "address"
            except Exception:  # noqa: BLE001
                pass
            props.append({k: v for k, v in p.items() if v is not None})
    return {"properties": props, "seen": seen, "errors": errors}

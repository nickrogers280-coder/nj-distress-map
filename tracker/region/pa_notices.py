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
from datetime import datetime, timedelta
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
    m = re.search(r"Improvements?(?: erected)? (?:thereon(?: are)?|consists? of):?\s*(?:a |an )?([^\n]+)", text, re.I) or \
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


LAWRENCE = "https://www.lawrencecountypa.gov/departments/sheriff"


def lawrence(http: Http) -> list[dict]:
    """The sheriff's own 'Current Sheriff Sale List' PDF (the auction itself runs on RealForeclose, which isn't read)."""
    html = http.get(LAWRENCE).text
    m = re.search(r'href="([^"]+\.pdf)"[^>]*>\s*Current Sheriff Sale List', html, re.I)
    if not m:
        return []
    url = urljoin(LAWRENCE, m.group(1))
    text = pdf_text(http, url)
    hm = re.search(rf"SHERIFF SALES\s+\w+,\s+({_MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})", text, re.I)
    sale = datetime.strptime(f"{hm.group(1).title()} {hm.group(2)} {hm.group(3)}", "%B %d %Y").date().isoformat() if hm else None
    out = []
    for no, chunk in re.findall(r"Sale No\.\s*(\d+)\s*\n(.*?)(?=\n\s*Sale No\.|\Z)", text, re.S):
        if not re.search(r"Plaintiff", chunk):
            continue
        # Lines read wrapped; strip the 'Improvements thereon: Parcel No' case (no description given).
        chunk = re.sub(r"Improvements thereon:\s*(?=Parcel No)", "", chunk)
        d = parse_notice(chunk)
        flat = re.sub(r"\s+", " ", chunk)
        im = re.search(r"Improvements?(?: erected)? (?:thereon|consists? of)[:\s]*(?:a |an )?(.+?)(?:\.\s|\s+Parcel No|\s+Being:|$)", flat, re.I)
        d["improvements"] = im.group(1).strip() if im else ""
        d.update({"sale_date": sale, "sale_no": no, "url": url})
        out.append(d)
    return out


TIOGA = "https://tiogacountypa.us/departments/sheriff-s-office/civil-division"
LEBANON = "https://lebanoncountypa.gov/departments/sheriffs-office"


def _sale_date(text: str) -> str | None:
    """CountySuite handbills state the sale day as e.g. 'WEDNESDAY, JANUARY 13, 2027'."""
    m = re.search(rf"(?:MONDAY|TUESDAY|WEDNESDAY|THURSDAY|FRIDAY),\s+({_MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})", text, re.I)
    return datetime.strptime(f"{m.group(1).title()} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat() if m else None


def tioga(http: Http) -> list[dict]:
    """One CountySuite handbill PDF per listing, linked from the Civil Division page ('122 CV 2026 Farmington Township')."""
    html = http.get(TIOGA).text
    out = []
    for m in re.finditer(r'href="(/getmedia/[^"]+\.pdf)"[^>]*>\s*(\d+ CV \d{4}[^<]*?)\s*(?:\(opens|<)', html):
        url = urljoin(TIOGA, m.group(1))
        try:
            text = pdf_text(http, url)
        except Exception as e:  # noqa: BLE001
            log.warning("Tioga handbill %s: %s", url, e)
            continue
        d = parse_notice(text)
        d.update({"sale_date": _sale_date(text) or d.get("sale_date"), "sale_no": m.group(2).strip(), "url": url})
        out.append(d)
    return out


def lebanon(http: Http) -> list[dict]:
    """The sheriff's current 'Sheriff Sale Advertisement' PDF (all handbills in one file); the auction itself runs on
    RealForeclose, which isn't read."""
    html = http.get(LEBANON).text
    m = re.search(r'href="([^"]+\.pdf)"[^>]*>\s*Sheriff Sale Advertisement', html, re.I)
    if not m:
        return []
    url = urljoin(LEBANON, m.group(1))
    text = pdf_text(http, url)
    out = []
    for i, chunk in enumerate(re.split(r"\n\s*SHERIFF.S SALE\s*\n", text)[1:], 1):
        if not re.search(r"Writ of Execution|PROPERTY OF", chunk, re.I):
            continue
        d = parse_notice(chunk)
        d.update({"sale_date": _sale_date(chunk) or d.get("sale_date"), "sale_no": str(i), "url": url})
        out.append(d)
    return out


# ---- county legal journals (Conference of County Legal Journals' public database, palegalads.org) -----------------
# Each county bar's legal journal is the court-designated publication for sheriff sale notices.
PALEGALADS = "https://www.palegalads.org"
PLA_COUNTY_ID = {"Northampton": 51, "Northumberland": 52}


def _journal_issues(http: Http, county: str, months: int = 3) -> list[tuple[str, str]]:
    """(published date ISO, PDF url) for the county's recent journal issues that mention sheriff sales, newest first."""
    today = datetime.now().date()
    start = (today.replace(day=1) - timedelta(days=31 * (months - 1))).replace(day=1)
    r = http.s.post(PALEGALADS + "/search", timeout=90, data={
        "keywords": "sheriff", "county": str(PLA_COUNTY_ID[county]), "post_month": str(start.month), "post_year": str(start.year),
        "post_month2": str(today.month), "post_year2": str(today.year), "submit": "Search"})
    html = r.text
    out = []
    for href, date_s in re.findall(r'href="(https://www\.palegalads\.org/legal-ads/[^"]+)".*?(\w+ \d{1,2}, \d{4})', html, re.S):
        try:
            d = datetime.strptime(date_s, "%B %d, %Y").date().isoformat()
        except ValueError:
            continue
        page = http.get(href).text
        pm = re.search(r'href="(https://www\.palegalads\.org/journals/pdf/[^"#]+\.pdf)"', page)
        if pm:
            out.append((d, pm.group(1)))
    return sorted(set(out), reverse=True)


def _plain_pdf_text(http: Http, url: str) -> str:
    """Reading-order text (journals are set in two columns, which -layout interleaves)."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(http.get(url).content)
        f.flush()
        return subprocess.run(["pdftotext", f.name, "-"], capture_output=True, text=True, timeout=180).stdout


def _columns_pdf_text(http: Http, url: str) -> str:
    """Two-column journal pages read left column then right column, page by page."""
    with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
        f.write(http.get(url).content)
        f.flush()
        info = subprocess.run(["pdfinfo", f.name], capture_output=True, text=True).stdout
        pages = int(re.search(r"Pages:\s+(\d+)", info).group(1))
        w, h = [float(x) for x in re.search(r"Page size:\s+([\d.]+) x ([\d.]+)", info).groups()]
        parts = []
        for pg in range(1, pages + 1):
            for x0 in (0, w / 2):
                parts.append(subprocess.run(["pdftotext", "-f", str(pg), "-l", str(pg), "-x", str(int(x0)), "-y", "0",
                                             "-W", str(int(w / 2)), "-H", str(int(h)), f.name, "-"],
                                            capture_output=True, text=True, timeout=60).stdout)
        return "\n".join(parts)


def _date_after(pattern: str, text: str) -> str | None:
    m = re.search(pattern + rf"\s*({_MONTHS})\s+(\d{{1,2}}),\s*(\d{{4}})", text, re.I | re.S)
    return datetime.strptime(f"{m.group(1).title()} {m.group(2)} {m.group(3)}", "%B %d %Y").date().isoformat() if m else None


def northampton(http: Http) -> list[dict]:
    """Northampton County Reporter: 'SHERIFF'S SALE OF VALUABLE REAL ESTATE' list (No. C-48-CV-..., Property Address,
    UPI/Tax Parcel Number, 'THEREON BEING ERECTED ...')."""
    for published, url in _journal_issues(http, "Northampton"):
        text = _plain_pdf_text(http, url)
        i = text.find("SHERIFF\u2019S SALE OF") if "SHERIFF\u2019S SALE OF" in text else text.find("SHERIFF'S SALE OF")
        if i < 0 or "Property Address" not in text[i:]:
            continue
        sec = text[i:]
        sale = _date_after(r"Sheriff of Northampton County.{0,80}?on(?:\s+\w+day,)?", sec)
        out = []
        for m in re.finditer(r"No\.\s*(C-48-CV-\d{4}-\d+)(.*?)(?=No\.\s*C-48-CV-|\Z)", sec, re.S):
            body = re.sub(r"\s+", " ", m.group(2))
            vm = re.search(r"\)\s*(.+?)\s+vs\.?\s+(.+?)\s+Property Address", body)
            am = re.search(r"Property Address:\s*(.+?PA\s*\d{5})", body)
            um = re.search(r"UPI/Tax Parcel Number:\s*(\S+)", body)
            im = re.search(r"THEREON BEING ERECTED\s*(?:a |an )?(.+?)(?:\.|$)", body, re.I)
            out.append({"docket": m.group(1), "plaintiff": vm.group(1) if vm else "", "owner": vm.group(2) if vm else "",
                        "address": am.group(1) if am else "", "parcel": um.group(1) if um else "",
                        "improvements": im.group(1).strip() if im else "", "sale_date": sale, "sale_no": m.group(1), "url": url})
        if out:
            return out
    return []


def northumberland(http: Http) -> list[dict]:
    """Northumberland Legal Journal: 'SHERIFF'S SALE OF REAL ESTATE' — 'Property of X, known as ADDRESS, Improvements
    Thereon: ..., Tax Parcel No. ..., upon a Judgment at CV-.., PLAINTIFF against X, in the amount of $...'."""
    for published, url in _journal_issues(http, "Northumberland"):
        text = re.sub(r"\s+", " ", _columns_pdf_text(http, url))
        i = re.search(r"SHERIFF.S SALE OF REAL ESTATE", text, re.I)
        if not i:
            continue
        sec = text[i.start():]
        sale = _date_after(r"exposed at public sale,? on(?:\s+\w+day,)?", sec)
        out = []
        for m in re.finditer(r"Property of ((?:(?!Property of).){3,400}?), known as ((?:(?!Property of).){5,160}?\d{5}),\s*Improvements Thereon:\s*((?:(?!Property of).){3,200}?),\s*Tax Parcel (?:ID )?Nos?\.?:?\s*([\d\-A-Z ]+?)(?:,| and)(?:(?!Property of).){0,80}?upon a Judgment at (CV-?\s?\d{2}\s?-\s?\d+),\s*((?:(?!Property of).){3,250}?) against (?:(?!Property of).){3,500}? in the amount of \$([\d,]+\.\d\d)", sec):
            out.append({"owner": m.group(1), "address": m.group(2), "improvements": m.group(3), "parcel": m.group(4).strip(),
                        "docket": m.group(5), "plaintiff": m.group(6), "debt": money(m.group(7)), "sale_date": sale,
                        "sale_no": m.group(5), "url": url})
        if out:
            return out
    return []


SOURCES = {"Lackawanna": (lackawanna, LACKAWANNA), "Mifflin": (mifflin, MIFFLIN), "Lawrence": (lawrence, LAWRENCE),
           "Northampton": (northampton, PALEGALADS), "Northumberland": (northumberland, PALEGALADS),
           "Tioga": (tioga, TIOGA), "Lebanon": (lebanon, LEBANON)}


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

"""Sheriff sale lists for the counties that don't publish on CivilView.

Each county's own sheriff site is read into the same ListingRow / SaleDetail shapes the
CivilView reader produces, so the pipeline treats every county alike.

County IDs here are our own (CivilView has none for these sites) and sit above 100 so they
never collide with CivilView's.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

from .civilview import CivilViewClient, ListingRow, SaleDetail, clean, parse_date, parse_money

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (compatible; NJ-Distress-Tracker/1.0)"

from .counties import OWN_SITES  # noqa: E402,F401


# ---------------------------------------------------------------- fetching

class Fetcher:
    """requests for plain pages and PDFs; a headless browser for pages built by script."""

    def __init__(self, timeout: int = 60):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = UA
        self.timeout = timeout

    def get(self, url: str) -> requests.Response:
        r = self.s.get(url, timeout=self.timeout)
        r.raise_for_status()
        return r

    def rendered(self, url: str, wait_ms: int = 5000) -> str:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            b = pw.chromium.launch(headless=True)
            try:
                p = b.new_page(user_agent=UA)
                p.goto(url, wait_until="domcontentloaded", timeout=90000)
                p.wait_for_timeout(wait_ms)
                return p.content()
            finally:
                b.close()

    def pdf_text(self, url: str, ocr: bool = False) -> str:
        data = self.get(url).content
        return pdf_bytes_text(data, ocr=ocr)


def pdf_bytes_text(data: bytes, ocr: bool = False, max_pages: int = 3) -> str:
    """Text of a PDF; with ocr=True a scanned PDF (no text layer) is read with tesseract."""
    if not shutil.which("pdftotext"):
        raise RuntimeError("pdftotext (poppler-utils) is not installed")
    with tempfile.TemporaryDirectory() as d:
        path = f"{d}/doc.pdf"
        with open(path, "wb") as f:
            f.write(data)
        out = subprocess.run(["pdftotext", "-layout", path, "-"], capture_output=True, timeout=120)
        text = out.stdout.decode("utf-8", "replace")
        if text.strip() or not ocr or not shutil.which("tesseract"):
            return text
        subprocess.run(["pdftoppm", "-r", "200", "-gray", "-png", "-l", str(max_pages), path, f"{d}/p"],
                       capture_output=True, timeout=180)
        parts = []
        for png in sorted(p for p in __import__("os").listdir(d) if p.endswith(".png")):
            r = subprocess.run(["tesseract", f"{d}/{png}", "-", "--psm", "4"], capture_output=True, timeout=180)
            parts.append(r.stdout.decode("utf-8", "replace"))
        return "\n".join(parts)


# ---------------------------------------------------------------- Sussex (Wix table)

SUSSEX_URL = "https://www.sussexcountysheriff.com/foreclosure-listings"
SUSSEX_COLS = ["case", "docket", "sale_date", "plaintiff", "defendant", "attorney", "attorney_phone",
               "judgment", "address", "city", "status", "buyer", "price", "upset"]
SUSSEX_OPEN = re.compile(r"^(open|bankruptcy hold|adjourn\w*|)$", re.I)


def parse_sussex(html: str, cid: int = 104) -> list[tuple[ListingRow, SaleDetail]]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.select("tr"):
        tds = tr.find_all("td")
        if len(tds) < len(SUSSEX_COLS):
            continue
        c = dict(zip(SUSSEX_COLS, (clean(td.get_text(" ", strip=True)) for td in tds)))
        if not c["case"] or not re.match(r"^\d{6,}$", c["case"]):
            continue
        a = tds[0].find("a", href=True)
        status = c["status"] or "Open"
        if c["buyer"] and "plaintiff" not in status.lower():
            status_line = f"{status}: {c['buyer']}" + (f" for {c['price']}" if c["price"] else "")
        else:
            status_line = status
        sale_date = parse_date(c["sale_date"])
        det = SaleDetail(
            property_id=f"{cid}-{c['case']}", county="Sussex", sheriff_number=c["case"],
            court_case=c["docket"], sale_date=sale_date, plaintiff=c["plaintiff"], defendant=c["defendant"],
            address=f"{c['address']}, {c['city']}".strip(", "), street=c["address"], city=c["city"].upper(),
            judgment=parse_money(c["judgment"]), upset=parse_money(c["upset"]),
            attorney=c["attorney"], attorney_phone=c["attorney_phone"],
            status_history=[(status_line, sale_date)],
            extra={k: v for k, v in {"buyer": c["buyer"], "price": c["price"],
                                     "source_url": SUSSEX_URL, "ad_url": a["href"] if a else ""}.items() if v},
        )
        row = ListingRow(property_id=det.property_id, county_id=cid, sheriff_number=c["case"],
                         sale_date=sale_date, status=status, address=c["address"],
                         plaintiff=c["plaintiff"], defendant=c["defendant"])
        out.append((row, det))
    return out


class SussexReader:
    cid = 104
    url = SUSSEX_URL

    def __init__(self, fetch: Fetcher):
        self.f = fetch
        self._rows: list | None = None

    def _all(self):
        if self._rows is None:
            html = self.f.get(self.url).text
            rows = parse_sussex(html, self.cid)
            if len(rows) < 20:        # table built by script on this load: render it
                rows = parse_sussex(self.f.rendered(self.url), self.cid)
            self._rows = rows
        return self._rows

    def open(self):
        return [(r, d) for r, d in self._all() if SUSSEX_OPEN.match(r.status or "")]

    def sold(self):
        return [(r, d) for r, d in self._all() if not SUSSEX_OPEN.match(r.status or "")]

    def enrich(self, det: SaleDetail) -> SaleDetail:
        """Add the published ad's text (it gives block and lot)."""
        url = det.extra.get("ad_url")
        still_open = SUSSEX_OPEN.match(det.status_history[-1][0] if det.status_history else "")
        if url and not det.description and still_open:
            try:
                det.description = clean(self.f.pdf_text(url, ocr=True))[:4000]
            except Exception as e:  # noqa: BLE001
                log.warning("Sussex: ad %s unreadable: %s", det.sheriff_number, e)
        return det


# ---------------------------------------------------------------- Warren (Wix dataset)

WARREN_URL = "https://www.wcsheriffnj.gov/foreclosuresv2"


def warren_status(raw: str) -> str:
    """'SOLD $100' -> 'Sold to Plaintiff for $100' (the plaintiff's opening bid); a higher price is
    an outside buyer. Anything not sold or cancelled is still pending."""
    s = clean(raw)
    m = re.match(r"^SOLD\b[\s\-]*(\$?[\d,]+(?:\.\d\d)?)?", s, re.I)
    if m:
        price = parse_money(m.group(1) or "")
        if price is not None and price <= 1000:
            return f"Sold to Plaintiff for ${price:,.2f}"
        return f"Sold to 3rd Party Purchaser for ${price:,.2f}" if price else "Sold"
    if re.match(r"^CANCEL", s, re.I):
        return "Cancelled"
    if re.match(r"^BANKRUPT", s, re.I):
        return "Bankruptcy Hold"
    return "Open"     # blank, or a note such as 'Subject to Prior Mtg $160,000.00'



def parse_warren(html: str, cid: int = 105) -> list[tuple[ListingRow, SaleDetail]]:
    key = '"recordsByCollectionId":'
    i = html.find(key)
    if i < 0:
        return []
    obj, _ = json.JSONDecoder().raw_decode(html[i + len(key):])
    out = []
    for coll in obj.values():
        for r in coll.values():
            sn = clean(r.get("sheriffsNo"))
            if not sn:
                continue
            status = warren_status(r.get("status") or "")
            sale_date = parse_date(r.get("saleDate1"))
            block, lot = clean(r.get("block")), clean(r.get("lot"))
            muni = clean(r.get("municipality"))
            parcel = f"Block {block} Lot {lot}" if block and lot else ""
            det = SaleDetail(
                property_id=f"{cid}-{sn}", county="Warren", sheriff_number=sn,
                court_case=clean(r.get("docketNo")), sale_date=sale_date,
                plaintiff=clean(r.get("plaintiff")), defendant=clean(r.get("defendant")),
                address=f"{clean(r.get('streetAddress3'))}, {muni}".strip(", "),
                street=clean(r.get("streetAddress3")), city=muni.upper(),
                upset=parse_money(r.get("upsetAmount3")), attorney=clean(r.get("attorneyName")),
                attorney_phone=clean(r.get("attorneyPhone")), parcel_text=parcel,
                status_history=[(status, sale_date)], extra={"source_url": WARREN_URL},
            )
            row = ListingRow(property_id=det.property_id, county_id=cid, sheriff_number=sn, sale_date=sale_date,
                             status=status, address=det.street, plaintiff=det.plaintiff, defendant=det.defendant)
            out.append((row, det))
    return out


class WarrenReader:
    cid = 105
    url = WARREN_URL

    def __init__(self, fetch: Fetcher):
        self.f = fetch
        self._rows: list | None = None

    def _all(self):
        if self._rows is None:
            rows = parse_warren(self.f.get(self.url).text, self.cid)
            if not rows:
                rows = parse_warren(self.f.rendered(self.url), self.cid)
            self._rows = rows
        return self._rows

    def open(self):
        return [(r, d) for r, d in self._all() if SUSSEX_OPEN.match(r.status or "")]

    def sold(self):
        return [(r, d) for r, d in self._all() if not SUSSEX_OPEN.match(r.status or "")]


# ---------------------------------------------------------------- Ocean (PDF list for the next sale)

OCEAN_PAGE = "https://sheriff.co.ocean.nj.us/frmForeclosures"
_OCEAN_DOCKET = re.compile(r"^F(\d{6})(\d{2})$")


def ocean_docket(raw: str) -> str:
    m = _OCEAN_DOCKET.match(raw or "")
    return f"F-{m.group(1)}-{m.group(2)}" if m else (raw or "")


def parse_ocean(text: str, cid: int = 102, source_url: str = OCEAN_PAGE) -> list[tuple[ListingRow, SaleDetail]]:
    """Ocean's 'Foreclosure Listing' PDF (pdftotext -layout): one block per sale, starting 'CH 778683'."""
    m = re.search(r"LISTING FOR (\d{1,2}/\d{1,2}/\d{4})", text)
    sale_date = parse_date(m.group(1)) if m else None
    blocks = re.split(r"(?m)^\s*CH\s+(?=\d{5,})", text)[1:]
    out = []
    for b in blocks:
        lines = b.splitlines()
        sn = lines[0].strip().split()[0]
        pl = re.search(r"PLAINTIFF\s+(.+?)\s{2,}\$?([\d,]+\.\d\d)(.*)$", b, re.M) or \
            re.search(r"PLAINTIFF\s+(.+?)\s*\$([\d,]+\.\d\d)(.*)$", b, re.M)
        de = re.search(r"^\s*(F\d{8})?\s+DEFENDANT\s+(.+?)\s*$", b, re.M)
        at = re.search(r"ATTORNEY\s+(.+?)\s+(\d{3}-\d{3}-\d{4})", b)
        ad = re.search(r"SEQ\s+\d+\s+(.+?)\s{2,}(.+?)\s+NJ\s+(\d{5})", b)
        lb = re.findall(r"Lot:\s*(\S[^\n]*?)\s{2,}Block:\s*(\S+)", b)
        tail = clean(pl.group(3)) if pl else ""
        status = "Cancelled" if re.search(r"CANCEL", tail, re.I) else ("Bankruptcy Hold" if re.search(r"BANKR", tail, re.I) else "Open")
        street, city, zipc = (clean(ad.group(1)), clean(ad.group(2)).upper(), ad.group(3)) if ad else ("", "", "")
        parcel = "; ".join(f"Block {blk} Lot {lot.strip()}" for lot, blk in lb)
        docket = ocean_docket(de.group(1) if de and de.group(1) else "")
        det = SaleDetail(
            property_id=f"{cid}-{sn}", county="Ocean", sheriff_number=sn, court_case=docket, sale_date=sale_date,
            plaintiff=clean(pl.group(1)) if pl else "", defendant=clean(de.group(2)) if de else "",
            address=f"{street}, {city} NJ {zipc}".strip(", "), street=street, city=city, zip=zipc,
            upset=parse_money(pl.group(2)) if pl else None,
            attorney=clean(at.group(1)) if at else "", attorney_phone=at.group(2) if at else "",
            parcel_text=parcel, description=clean(b)[:2000],
            status_history=[(status, sale_date)], extra={"source_url": source_url},
        )
        row = ListingRow(property_id=det.property_id, county_id=cid, sheriff_number=sn, sale_date=sale_date,
                         status=status, address=street, plaintiff=det.plaintiff, defendant=det.defendant)
        out.append((row, det))
    return out


class OceanReader:
    cid = 102
    url = OCEAN_PAGE

    def __init__(self, fetch: Fetcher):
        self.f = fetch
        self._rows: list | None = None

    def pdf_url(self) -> str:
        soup = BeautifulSoup(self.f.get(self.url).text, "lxml")
        for a in soup.find_all("a", href=True):
            if re.search(r"foreclosure\s+listing", a.get_text(" ", strip=True), re.I):
                return requests.compat.urljoin(self.url, a["href"].replace("//WebContentFiles//", "/WebContentFiles/"))
        raise LookupError("Ocean: no 'Foreclosure Listing' link on the sheriff's page")

    def _all(self):
        if self._rows is None:
            url = self.pdf_url()
            self._rows = parse_ocean(self.f.pdf_text(url), self.cid, url)
        return self._rows

    def open(self):
        return [(r, d) for r, d in self._all() if r.status != "Cancelled"]

    def sold(self):
        return []


# ---------------------------------------------------------------- Somerset and Mercer (read in a browser)

SOMERSET_URL = "https://www.somersetcountynj.gov/government/elected-officials/sheriff-s-office/divisions/sheriff-sales"
MERCER_URL = "https://www.mercercounty.org/government/sheriff-/informational/sheriff-s-foreclosure-sale"
LISTS_DIR = Path(__file__).resolve().parent.parent / "data" / "county_lists"
MAX_AGE_DAYS = 5       # weekday reads: allows a weekend plus a missed day or two
_DONE = re.compile(r"^(cancel|settled|redee|redempt|reinstated|sold|minimum bid|vacated|dismissed|withdrawn)", re.I)


def list_status(raw: str) -> str:
    s = clean(raw)
    if re.match(r"^sold\b.*\bto plaintiff\b", s, re.I):
        m = re.search(r"\$[\d,.]*\d", s)
        return "Sold to Plaintiff" + (f" for {m.group(0)}" if m else "")
    if re.match(r"^sold\b", s, re.I):
        m = re.search(r"\$[\d,.]*\d", s)
        return "Sold to 3rd Party Purchaser" + (f" for {m.group(0)}" if m else "")
    if re.match(r"^cancel", s, re.I):
        return "Cancelled"
    if re.search(r"bankr", s, re.I):
        return "Bankruptcy Hold"
    return s


def _short_date(text: str) -> str | None:
    """'01/05/27' or '01/05/2027' -> '2027-01-05'; Somerset's '00/00/00' (no date set) -> None."""
    m = re.match(r"^(\d\d)/(\d\d)/(\d\d)$", clean(text))
    return parse_date(f"{m.group(1)}/{m.group(2)}/20{m.group(3)}") if m else parse_date(text)


def parse_somerset(doc: dict, cid: int = 103) -> list[tuple[ListingRow, SaleDetail]]:
    out = []
    for num, (raw_date, raw) in doc["sales"].items():
        done = bool(_DONE.match(raw))
        held = raw.lower().startswith("[bankruptcy]")
        status = list_status(raw) if done else ("Bankruptcy Hold" if held else "Scheduled")
        listed = "" if done else clean(re.sub(r"^\[[^\]]*\]", "", raw))
        ad = doc.get("ads", {}).get(num) or {}
        sale_date = _short_date(raw_date)
        street, _, town = listed.rpartition(",")
        if not street:
            street, town = listed or ad.get("street", ""), ""
        # The list uses mailing names ("Somerset", "Belle Mead"); the ad names the municipality.
        city = re.sub(r"^(township|borough|town|city|village) of ", "", ad.get("town", ""), flags=re.I) or clean(town)
        street = clean(re.split(r"\s(?:a/?k/?a|f/?k/?a)\s", street, flags=re.I)[0])
        det = SaleDetail(
            property_id=f"{cid}-{num}", county="Somerset", sheriff_number=num, court_case=ad.get("docket", ""),
            sale_date=sale_date, plaintiff=ad.get("plaintiff", ""), defendant=ad.get("defendant", ""),
            address=f"{street}, {clean(town) or city}".strip(", "), street=street, city=city.upper(),
            judgment=parse_money(ad.get("judgment")), upset=parse_money(ad.get("upset")),
            attorney=ad.get("attorney", ""), status_history=[(status, sale_date)],
            parcel_text=f"Block {ad['block']} Lot {ad['lot']}" if ad.get("block") and ad.get("lot") else "",
            extra={"source_url": SOMERSET_URL})
        out.append((ListingRow(property_id=det.property_id, county_id=cid, sheriff_number=num, sale_date=sale_date,
                               status=status, address=street, plaintiff=det.plaintiff, defendant=det.defendant), det))
    return out


def parse_mercer(doc: dict, cid: int = 101) -> list[tuple[ListingRow, SaleDetail]]:
    out = []
    for num, r in doc["sales"].items():
        # Mercer doesn't say who bought, so a sale here never counts as bank-owned; the state's deed
        # records settle that later.
        raw = clean(r["status"])
        status = re.sub(r"^sold\b\s*", "Sold, buyer not stated ", raw, flags=re.I).strip() if re.match(r"sold\b", raw, re.I) else list_status(raw)
        sale_date = parse_date(r["date"])
        m = re.match(r"^(.*?),?\s*(?:NJ|NEW JERSEY)\s*(\d{5})?", clean(r["address"]), re.I)
        place, zipc = (m.group(1), m.group(2) or "") if m else (clean(r["address"]), "")
        place = re.sub(r"\s+TRENTON \((.+?)\)$", r" \1", place, flags=re.I)      # "TRENTON (HAMILTON TWP)"
        town = re.search(r"\s((?:EAST |WEST )?(?:WINDSOR|TRENTON|HAMILTON|EWING|LAWRENCE(?:VILLE)?|PRINCETON|HOPEWELL|"
                         r"HIGHTSTOWN|PENNINGTON|ROBBINSVILLE|MERCERVILLE)(?: TOWNSHIP| TWP\.?| BOROUGH)?)$", place, re.I)
        city = town.group(1) if town else ""
        street = place[:town.start()].strip(" ,") if town else place
        det = SaleDetail(
            property_id=f"{cid}-{num}", county="Mercer", sheriff_number=num, court_case=r["docket"], sale_date=sale_date,
            plaintiff=r["plaintiff"], defendant=r["defendant"], address=clean(r["address"]), street=street,
            city=city.upper(), zip=zipc, upset=parse_money(r["upset"]), attorney_phone=r["phone"],
            status_history=[(status, sale_date)], extra={"source_url": MERCER_URL})
        out.append((ListingRow(property_id=det.property_id, county_id=cid, sheriff_number=num, sale_date=sale_date,
                               status=status, address=street, plaintiff=det.plaintiff, defendant=det.defendant), det))
    return out


class BrowserListReader:
    """A list that was read in a browser and committed to data/county_lists/<county>.json."""

    def __init__(self, cid: int, name: str, parse, directory: Path | None = None, today=None):
        self.cid, self.name, self.parse = cid, name, parse
        self.path = (directory or LISTS_DIR) / f"{name.lower()}.json"
        self.today = today or datetime.now().date()

    def _all(self):
        if not self.path.exists():
            raise LookupError(f"{self.name}: the list has not been read yet")
        doc = json.loads(self.path.read_text())
        age = (self.today - datetime.fromisoformat(doc["read_at"]).date()).days
        if age > MAX_AGE_DAYS:
            raise LookupError(f"{self.name}: the list was last read {age} days ago")
        return self.parse(doc), doc

    def _is_open(self, row, doc) -> bool:
        if _DONE.match(row.status or ""):
            return False
        if self.cid == 103:      # without its ad a sale has no block/lot or parties; wait until it's read
            return row.sheriff_number in doc.get("ads", {})
        if row.status == "Bankruptcy Hold":
            return True
        return bool(row.sale_date and row.sale_date >= self.today.isoformat())

    def open(self):
        pairs, doc = self._all()
        rows = [(r, d) for r, d in pairs if self._is_open(r, doc)]
        if not rows:
            raise LookupError(f"{self.name}: no upcoming sales on the county's list (posted {doc.get('updated') or 'date unknown'})")
        return rows

    def sold(self):
        """Outcomes, for sales whose address is known (Somerset drops the address once a sale is over)."""
        try:
            pairs, _ = self._all()
        except LookupError:
            return []
        return [(r, d) for r, d in pairs if _DONE.match(r.status or "") and d.street]


# ---------------------------------------------------------------- router

class SheriffRouter:
    """CivilView for CivilView counties, the county's own site for the rest."""

    def __init__(self, cv: CivilViewClient, readers: dict | None = None):
        self.cv = cv
        self.readers = readers if readers is not None else default_readers()
        self._details: dict[str, tuple[object, SaleDetail]] = {}

    def list_open(self, cid: int) -> list[ListingRow]:
        r = self.readers.get(cid)
        if r is None:
            return self.cv.list_open(cid)
        if hasattr(r, "sold"):
            self._keep(r, r.sold())     # so a sale that just left the open list resolves to its outcome
        return self._keep(r, r.open())

    def list_sold(self, cid: int) -> list[ListingRow]:
        r = self.readers.get(cid)
        if r is None:
            return self.cv.list_sold(cid)
        return self._keep(r, r.sold()) if hasattr(r, "sold") else []

    def _keep(self, reader, pairs):
        for row, det in pairs:
            self._details[row.property_id] = (reader, det)
        return [row for row, _ in pairs]

    def detail(self, property_id: str) -> SaleDetail:
        pid = str(property_id)
        if pid in self._details:
            reader, det = self._details[pid]
            return reader.enrich(det) if hasattr(reader, "enrich") else det
        if re.match(r"^1\d\d-", pid):
            raise LookupError("own-site listing is no longer on the county's list")
        return self.cv.detail(pid)

    @staticmethod
    def listing_url(rec: dict) -> str:
        url = READER_URLS.get(rec.get("county_id"))
        return url or CivilViewClient.listing_url(rec)


READER_URLS: dict[int, str] = {101: MERCER_URL, 102: OCEAN_PAGE, 103: SOMERSET_URL, 104: SUSSEX_URL, 105: WARREN_URL}


def default_readers() -> dict:
    f = Fetcher()
    return {101: BrowserListReader(101, "Mercer", parse_mercer), 102: OceanReader(f),
            103: BrowserListReader(103, "Somerset", parse_somerset), 104: SussexReader(f), 105: WarrenReader(f)}

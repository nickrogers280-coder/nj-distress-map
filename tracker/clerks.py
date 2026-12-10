"""County clerk record sites, behind one small interface so every county's lis pendens go through
the same pipeline.

Each adapter returns lis pendens as "groups" (one per recorded document):
    {"instrument", "doc_type", "recorded" (ISO), "defendants", "plaintiffs", "town",
     optional "block", "lot", "street" when the index itself carries them}
and can return the document's pages as PNG images for OCR.

Systems covered:
  Sunrise PRESS      Essex, Passaic, Burlington, Monmouth   (headless browser)
  NewVision NG API   Mercer, Salem                          (plain JSON; the sites that add a
                                                             robot check are left alone)
  Union UCPA         Union                                  (headless browser; PDFs)
"""
from __future__ import annotations

import base64
import logging
import re
import time
from datetime import date, datetime, timedelta

log = logging.getLogger(__name__)

LENDERISH = re.compile(r"\b(BANK|TRUST|MORTGAGE|MTG|SAVINGS|FUND|CAPITAL|LOAN|LENDING|FINANC|CREDIT|SERVICING|"
                       r"ASSOCIATION|ASSN|N\.?A\.?|FSB|INS(URANCE)? CO|SBA|HOLDINGS|PARTNERS|INVESTOR|REIT|LP\b)", re.I)


def _iso(v) -> str | None:
    if not v:
        return None
    s = str(v)
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    return f"{m.group(3)}-{int(m.group(1)):02d}-{int(m.group(2)):02d}" if m else None


def _windows(start: date, end: date, days: int):
    cur = start
    while cur <= end:
        nxt = min(end, cur + timedelta(days=days - 1))
        yield cur, nxt
        cur = nxt + timedelta(days=1)


class Adapter:
    county_id: int
    county: str
    system: str

    def lp_groups(self, start: date, end: date, fore_re, plain_re, in_rem_re) -> list[dict]:
        raise NotImplementedError

    def discharge_groups(self, start: date, end: date, discharge_re) -> list[dict]:
        return []

    def doc_groups(self, label_re, start: date, end: date) -> list[dict]:
        """Documents of every type whose name matches, recorded between two dates (one group each)."""
        return []

    def pages(self, g: dict, max_pages: int = 8) -> list[bytes]:
        return []

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------- Sunrise PRESS
class PressAdapter(Adapter):
    system = "Sunrise PRESS"

    def __init__(self, county_id: int, county: str, base: str, browser, client_factory=None):
        from .press import BROWSER_UA, PressClient
        self.county_id, self.county = county_id, county
        self.ctx = browser.new_context(user_agent=BROWSER_UA, viewport={"width": 1400, "height": 1000}, ignore_https_errors=True)
        self.client = (client_factory or PressClient)(base, self.ctx.new_page())
        self.last_error = None

    def _groups(self, label_re, start, end):
        from .lispendens import group_instruments, index_rows
        return list(group_instruments(index_rows(self.client, label_re, start, end)).values())

    def lp_groups(self, start, end, fore_re, plain_re, in_rem_re):
        types = self.client.doc_types()
        fore = fore_re if any(fore_re.search(t) for t in types) else plain_re
        return self._groups(fore, start, end) + self._groups(in_rem_re, start, end)

    def discharge_groups(self, start, end, discharge_re):
        return self._groups(discharge_re, start, end)

    def doc_groups(self, label_re, start, end):
        return self._groups(label_re, start, end)

    def pages(self, g, max_pages=8):
        doc = self.client.open_document(g["instrument"])
        self.last_error = getattr(self.client, "last_error", None)
        if not doc:
            from .enrich import save_debug
            save_debug(self.client, f"lp-{self.county}-{g['instrument']}")
            return []
        tile, n = doc
        out = []
        for i in range(min(n, max_pages)):
            png = self.client.page_image(tile, i)
            if png:
                out.append(png)
        return out

    def close(self):
        try:
            self.ctx.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------- NewVision NG
class NewVisionAdapter(Adapter):
    """NewVision 'publicsearch' sites expose the JSON API their own page uses:
    POST api/search {DocTypes, FromDate, ToDate}  and  POST api/document {ID, Page} -> base64 PNG."""
    system = "NewVision public search"

    def __init__(self, county_id: int, county: str, base: str, session=None):
        import requests
        from .press import BROWSER_UA
        self.county_id, self.county, self.base = county_id, county, base.rstrip("/") + "/"
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = BROWSER_UA
        self._types = None
        self._towns = None
        self.last_error = None

    def _get(self, path):
        r = self.s.get(self.base + path, timeout=90)
        r.raise_for_status()
        return r.json()

    def _post(self, path, body):
        r = self.s.post(self.base + path, json=body, timeout=120)
        r.raise_for_status()
        return r.json()

    def doc_types(self) -> list[dict]:
        if self._types is None:
            self.s.get(self.base, timeout=60)
            flat = []
            for d in self._get("api/document/doctypes"):
                flat += d.get("children") or [d]
            seen, self._types = set(), []
            for d in flat:
                if d.get("value") and d["value"] not in seen:
                    seen.add(d["value"])
                    self._types.append(d)
        return self._types

    def town_name(self, code: str | None) -> str:
        """Index rows give a town code ('TRE') or name; turn a code into the municipality name."""
        code = (code or "").strip().upper()
        if self._towns is None:
            try:
                self._towns = [t.get("common_town_value") or "" for t in self._get("api/document/commonTowns")]
            except Exception:  # noqa: BLE001
                self._towns = []
        if len(code) <= 4:
            hits = [t for t in self._towns if t.upper().startswith(code)]
            if len(hits) == 1:
                return hits[0]
        return code

    def _codes(self, label_re, exclude=re.compile(r"DISCH|RELEAS|CANCEL|AMEND|RERECORD|PARTIAL", re.I)):
        return [d["value"] for d in self.doc_types() if label_re.search(d.get("name") or "") and not exclude.search(d["name"])]

    def _search(self, codes, start, end) -> list[dict]:
        rows = []
        for a, b in _windows(start, end, 31):
            got = self._post("api/search", {"MaxRows": 0, "RowsPerPage": 0, "StartRow": 0, "DocTypes": ",".join(codes),
                                            "FromDate": a.strftime("%Y%m%d"), "ToDate": b.strftime("%Y%m%d")})
            rows += got if isinstance(got, list) else []
        return rows

    def name_rows(self, name: str) -> list[dict]:
        """Every indexed document naming this party (the site's own party-name search)."""
        got = self._post("api/search", {"Party": name, "MaxRows": 0, "RowsPerPage": 0, "StartRow": 0})
        got = got if isinstance(got, list) else []
        if got and not getattr(self, "_logged_keys", False):
            log.info("%s name search row keys: %s", self.county, sorted(got[0].keys()))
            self._logged_keys = True
        names = {d["value"]: d["name"] for d in self.doc_types()}
        out = []
        for r in got[:500]:
            party, cross = (r.get("party_name") or "").strip(), (r.get("cross_party_name") or "").strip()
            # '*' marks the searched name as the 'from' party (grantor / mortgagor)
            from_side = str(r.get("party_type") or r.get("party_code") or r.get("direction") or "").strip() in ("1", "D", "F", "*", "From", "GR") \
                or str(r.get("from_party") or r.get("is_from") or "").lower() in ("true", "1", "*")
            out.append({"instrument": str(r.get("file_num") or r.get("doc_id")), "doc_id": r.get("doc_id"),
                        "doc_type": names.get(r.get("doc_type"), r.get("doc_type") or ""),
                        "recorded": _iso(r.get("rec_date")), "town": self.town_name(r.get("town")),
                        "block": (r.get("block") or "").strip(), "lot": (r.get("lot") or "").strip(),
                        "direct": party if from_side else cross, "indirect": cross if from_side else party})
        return out

    def _group(self, rows) -> list[dict]:
        names = {d["value"]: d["name"] for d in self.doc_types()}
        out: dict[str, dict] = {}
        for r in rows:
            key = str(r.get("file_num") or r.get("doc_id"))
            g = out.setdefault(key, {"instrument": key, "doc_id": r.get("doc_id"),
                                     "doc_type": names.get(r.get("doc_type"), r.get("doc_type") or ""),
                                     "recorded": _iso(r.get("rec_date")), "defendants": [], "plaintiffs": [],
                                     "town": self.town_name(r.get("town")), "block": (r.get("block") or "").strip() or None,
                                     "lot": (r.get("lot") or "").strip() or None,
                                     "street": (r.get("legal_1") or "").strip() or None})
            for name in (r.get("party_name"), r.get("cross_party_name")):
                name = (name or "").strip()
                if not name or name in g["defendants"] or name in g["plaintiffs"]:
                    continue
                # Party codes aren't consistent across these sites; lenders are easy to recognise.
                (g["plaintiffs"] if LENDERISH.search(name) else g["defendants"]).append(name)
        # An index "party" that is really the street (Mercer writes the address as a name) isn't a defendant.
        for g in out.values():
            g["defendants"] = [d for d in g["defendants"] if not (g.get("street") and d.split()[0:1] == g["street"].split()[0:1]
                                                                    and re.match(r"\d", d))]
        return list(out.values())

    def lp_groups(self, start, end, fore_re, plain_re, in_rem_re):
        lp_like = re.compile(r"LIS ?PEND|NOTICE OF FORECLOSURE|FORECLOS", re.I)
        codes = self._codes(lp_like)
        return self._group(self._search(codes, start, end)) if codes else []

    def discharge_groups(self, start, end, discharge_re):
        codes = [d["value"] for d in self.doc_types() if re.search(r"(DISCH|RELEAS|CANCEL).*(LIS ?PEND|FORECLOS)",
                                                                    d.get("name") or "", re.I)]
        return self._group(self._search(codes, start, end)) if codes else []

    def doc_groups(self, label_re, start, end):
        codes = [d["value"] for d in self.doc_types() if label_re.search(d.get("name") or "")]
        return self._group(self._search(codes, start, end)) if codes else []

    def pages(self, g, max_pages=8):
        out = []
        self.last_error = None
        try:
            meta = self._post("api/document", {"ID": " " + str(g["doc_id"])})
            n = int(meta.get("doc_pages") or 1)
            for i in range(1, min(n, max_pages) + 1):
                d = self._post("api/document", {"Convert": True, "ID": " " + str(g["doc_id"]), "Page": " " + str(i)})
                img = d.get("hi_res") or d.get("image")
                if img:
                    out.append(base64.b64decode(img))
                time.sleep(0.3)
        except Exception as e:  # noqa: BLE001
            self.last_error = f"document image ({e.__class__.__name__})"
            log.warning("%s: document %s image failed: %s", self.county, g.get("instrument"), e)
        return out


# ---------------------------------------------------------------------------- Union UCPA
class UnionAdapter(Adapter):
    system = "Union County UCPA"
    base = "https://clerk.ucnj.org/UCPA/"

    def __init__(self, county_id: int, county: str, browser):
        from .press import BROWSER_UA
        self.county_id, self.county = county_id, county
        self.ctx = browser.new_context(user_agent=BROWSER_UA, viewport={"width": 1400, "height": 1000}, ignore_https_errors=True)
        self.page = self.ctx.new_page()
        self.last_error = None

    def _search(self, label_re, start, end) -> list[dict]:
        out = []
        for a, b in _windows(start, end, 14):
            pg = self.page
            pg.goto(self.base + "DocIndex?s=date", wait_until="domcontentloaded", timeout=60000)
            opts = pg.eval_on_selector("select[name=dt]", "s => [...s.options].map(o => [o.value, o.text.trim()])")
            vals = [v for v, t in opts if label_re.search(t)]
            for v in vals:
                pg.goto(self.base + "DocIndex?s=date", wait_until="domcontentloaded", timeout=60000)
                pg.select_option("select[name=dt]", value=v)
                pg.fill("input[name=from]", a.strftime("%m/%d/%Y"))
                pg.fill("input[name=to]", b.strftime("%m/%d/%Y"))
                pg.fill("input[name=rpp]", "500")
                with pg.expect_navigation(timeout=90000):
                    pg.click("input[type=submit]")
                text = pg.inner_text("body")
                viewers = pg.eval_on_selector_all("a[href*='Viewer']", "els => els.map(e => e.href)")
                out += self.parse_results(text, viewers)
        return out

    _REC = re.compile(r"(Lis Pendens(?: Discharge)?|Foreclosure)\t(Defendant|Complainant)\t([^\t\n]+)\t(\d{1,2}/\d{1,2}/\d{4})"
                      r"[^\n]*\n(Defendant|Complainant)\t([^\t\n]+)\t(\d+/\d+)")

    @classmethod
    def parse_results(cls, text: str, viewers: list[str]) -> list[dict]:
        """Date-search results: each document is two lines,
           'Lis Pendens <tab> Defendant <tab> NAME <tab> 10/23/2026'  /  'Complainant <tab> NAME <tab> 62/535'."""
        from urllib.parse import unquote
        by_bp = {}
        for v in viewers:
            m = re.search(r"bp=([^&]+)", v)
            if m:
                by_bp.setdefault(unquote(m.group(1)), v)
        out = []
        for m in cls._REC.finditer(text):
            dt, t1, n1, rec, t2, n2, bp = m.groups()
            parties = {t1: n1.strip(), t2: n2.strip()}
            out.append({"instrument": bp, "doc_type": dt, "recorded": _iso(rec),
                        "defendants": [parties["Defendant"]] if parties.get("Defendant") else [],
                        "plaintiffs": [parties["Complainant"]] if parties.get("Complainant") else [],
                        "town": "", "viewer": by_bp.get(bp)})
        return out

    def lp_groups(self, start, end, fore_re, plain_re, in_rem_re):
        rows = self._search(re.compile(r"^\s*Lis Pendens\s*$", re.I), start, end)
        merged: dict[str, dict] = {}
        for g in rows:
            if re.search(r"DISCHARGE", g["doc_type"], re.I) or not g.get("viewer"):
                continue
            m = merged.setdefault(g["instrument"], {**g, "defendants": [], "plaintiffs": []})
            m["defendants"] += [d for d in g["defendants"] if d not in m["defendants"]]
            m["plaintiffs"] += [p for p in g["plaintiffs"] if p not in m["plaintiffs"]]
        return list(merged.values())

    def discharge_groups(self, start, end, discharge_re):
        rows = self._search(re.compile(r"^\s*Lis Pendens\s*$", re.I), start, end)
        return [g for g in rows if re.search(r"DISCHARGE", g["doc_type"], re.I)]

    def pages(self, g, max_pages=8):
        from .press import to_pngs
        self.last_error = None
        try:
            self.page.goto(g["viewer"], wait_until="domcontentloaded", timeout=60000)
            src = self.page.eval_on_selector_all("iframe[src*='.pdf'], embed[src*='.pdf'], object[data*='.pdf']",
                                                 "els => els.map(e => e.src || e.data)")
            if not src:
                self.last_error = "no PDF on the viewer page"
                return []
            r = self.page.request.get(src[0], timeout=90000)
            return to_pngs(r.body(), r.headers.get("content-type", ""))[:max_pages]
        except Exception as e:  # noqa: BLE001
            self.last_error = f"viewer ({e.__class__.__name__})"
            log.warning("Union: document %s failed: %s", g.get("instrument"), e)
            return []

    def close(self):
        try:
            self.ctx.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------- Acclaim (Hudson)
HUDSON_MUNIS = {"0901": "Bayonne", "0902": "East Newark", "0903": "Guttenberg", "0904": "Harrison", "0905": "Hoboken",
                "0906": "Jersey City", "0907": "Kearny", "0908": "North Bergen", "0909": "Secaucus",
                "0910": "Union City", "0911": "Weehawken", "0912": "West New York"}


class AcclaimAdapter(Adapter):
    """Harris Acclaim (Hudson). The site shows a disclaimer that the owner has OK'd accepting each run.
    Its index already carries the block, lot, municipality and address, so documents aren't read."""
    system = "Acclaim"

    def __init__(self, county_id: int, county: str, base: str, munis: dict | None = None, session=None):
        import requests
        from .press import BROWSER_UA
        self.county_id, self.county, self.base = county_id, county, base.rstrip("/") + "/"
        self.munis = munis or {}
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = BROWSER_UA
        self._ready = False
        self._types = None
        self.last_error = None

    def _start(self):
        if not self._ready:
            self.s.get(self.base, timeout=60)
            self.s.post(self.base + "search/Disclaimer", data={"Disclaimer": "true"}, timeout=60)
            page = self.s.get(self.base + "search/SearchTypeDocType", timeout=60).text
            # The page lists every type as 'NAME (CODE)' with its ids after a '|', e.g. 'LIS PENDENS (LIS PENDENS),...|130,131'.
            self._types = []
            for m in re.finditer(r'value="(\d+)"[^>]*>\s*(?:</?[^>]+>\s*)*([A-Z][^<]{2,80}?\([^)]+\))', page):
                self._types.append((m.group(1), m.group(2).strip()))
            self._page = page
            self._ready = True

    def _ids(self, rx) -> str | None:
        self._start()
        ids = [i for i, name in self._types if rx.search(name)]
        if not ids:
            m = re.search(r"LIS PENDENS \(LIS PENDENS\),LIS PENDENS BY MUNICIPALITY \(LIS PENDENS MUN\)\|([0-9,]+)", self._page)
            if m and rx.search("LIS PENDENS"):
                return m.group(1)
        return ",".join(ids) or None

    def _search(self, ids: str, start: date, end: date) -> list[dict]:
        rows = []
        for a, b in _windows(start, end, 31):
            form = {"DocTypes": ids, "DocTypesDisplay-input": "", "DocTypesDisplay": "", "DateRangeList": " ",
                    "RecordDateFrom": f"{a.month}/{a.day}/{a.year}", "RecordDateTo": f"{b.month}/{b.day}/{b.year}",
                    "X-Requested-With": "XMLHttpRequest"}
            self.s.post(self.base + "search/SearchTypeDocType?Length=6", data=form,
                        headers={"X-Requested-With": "XMLHttpRequest"}, timeout=120)
            page = 1
            while True:
                g = self.s.post(self.base + "Search/GridResults", data={"page": page, "pageSize": 500},
                                headers={"X-Requested-With": "XMLHttpRequest"}, timeout=120).json()
                got = g.get("data") or g.get("Data") or []
                rows += got
                total = g.get("total") or g.get("Total") or len(got)
                if not got or page * 500 >= total:
                    break
                page += 1
        return rows

    def _group(self, rows) -> list[dict]:
        out: dict[str, dict] = {}
        for r in rows:
            inst = str(r.get("InstrumentNumber") or r.get("TransactionId"))
            legal = r.get("DocLegalDescription") or ""
            lot = re.search(r"Lot:\s*([^\s]+)", legal)
            blk = re.search(r"Blk:\s*([^\s]+)", legal)
            mun = re.search(r"Municipality:\s*(\d{4})", legal)
            addr = re.search(r"Address:\s*(.+)$", legal)
            town = self.munis.get(mun.group(1)) if mun else ""
            street = addr.group(1).strip() if addr else None
            if street and town and street.upper().endswith(town.upper()):
                street = street[: -len(town)].strip()
            ms = re.search(r"/Date\((\d+)\)/", str(r.get("RecordDate") or ""))
            rec = datetime.utcfromtimestamp(int(ms.group(1)) / 1000).date().isoformat() if ms else None
            g = out.setdefault(inst, {"instrument": inst, "doc_type": f"{r.get('DocTypeDescription') or ''} {r.get('Comments') or ''}".strip(),
                                      "recorded": rec, "defendants": [], "plaintiffs": [], "town": town,
                                      "block": blk.group(1) if blk else None, "lot": lot.group(1) if lot else None,
                                      "street": street, "district": mun.group(1) if mun else None})
            for k, side in (("DirectName", "defendants"), ("IndirectName", "plaintiffs")):
                n = (r.get(k) or "").strip()
                if n and n not in g[side]:
                    g[side].append(n)
        return list(out.values())

    def lp_groups(self, start, end, fore_re, plain_re, in_rem_re):
        ids = self._ids(re.compile(r"^LIS PENDENS\b(?!.*DISCH)", re.I))
        return self._group(self._search(ids, start, end)) if ids else []

    def discharge_groups(self, start, end, discharge_re):
        ids = self._ids(re.compile(r"DISCH.*LIS ?PEND|LIS ?PEND.*(DISCH|CANCEL|RELEASE)", re.I))
        return self._group(self._search(ids, start, end)) if ids else []

    def doc_groups(self, label_re, start, end):
        self._start()
        ids = ",".join(i for i, name in self._types if label_re.search(name))
        return self._group(self._search(ids, start, end)) if ids else []


# ---------------------------------------------------------------------------- Avenu i2e (Gloucester)
class AvenuAdapter(Adapter):
    """Avenu Insights 'i2e' land records (uslandrecords.com), e.g. Gloucester. An ASP.NET page driven with
    a headless browser: Recorded Date Search by document type, then the document's parties and page images.
    The index has no block/lot, so each filing's pages are read (the clerk's cover page names them)."""
    system = "Avenu i2e"

    def __init__(self, county_id: int, county: str, base: str, browser):
        from .press import BROWSER_UA
        self.county_id, self.county, self.base = county_id, county, base
        self.ctx = browser.new_context(user_agent=BROWSER_UA, viewport={"width": 1400, "height": 1000},
                                       ignore_https_errors=True)
        self.page = self.ctx.new_page()
        self.page.on("dialog", lambda d: d.dismiss())
        self._types: list[tuple[str, str]] | None = None
        self.last_error = None

    # -- search
    def _settle(self, ms: int = 1500):
        self.page.wait_for_load_state("networkidle", timeout=90000)
        self.page.wait_for_timeout(ms)

    def _start(self):
        p = self.page
        if "uslandrecords" not in (p.url or ""):
            p.goto(self.base, wait_until="networkidle", timeout=90000)
        sel = "select[name='SearchCriteriaName1$DDL_SearchName']"
        if p.eval_on_selector(sel, "s => s.value") != "Recorded Land Recorded Date Search":
            p.select_option(sel, "Recorded Land Recorded Date Search")
            self._settle()
        if self._types is None:
            self._types = p.eval_on_selector("select[name$='DocumentType']",
                                             "s => [...s.options].map(o => [o.value, o.text.trim()])")

    def doc_types(self) -> list[str]:
        self._start()
        return [n for _, n in self._types]

    def name_rows(self, name: str) -> list[dict]:
        """Owner-name search (company names go in the last-name box); reads every result page."""
        p = self.page
        p.goto(self.base, wait_until="networkidle", timeout=90000)   # results hide the form: start fresh
        sel = "select[name='SearchCriteriaName1$DDL_SearchName']"
        if p.eval_on_selector(sel, "s => s.value") != "Recorded Land Name Search":
            p.select_option(sel, "Recorded Land Name Search")
            self._settle()
        from .parcels import looks_like_entity
        last, first = name, ""
        if not looks_like_entity(name) and len(name.split()) >= 2:      # people are indexed LAST FIRST
            last, first = name.split()[0], name.split()[1]
        p.fill("input[name$='ACSTextBox_LastName1']", last)
        p.fill("input[name$='ACSTextBox_FirstName1']", first)
        p.evaluate("""() => { const el = document.querySelector("input[name$='ACSTextBox_DateFrom']"); if (el) el.value = '1/1/2000'; }""")
        p.click("input[name$='btnSearch']")
        self._settle(2000)
        ok = p.query_selector("input[value='Ok'], button:has-text('Ok')")
        if ok and ok.is_visible():                 # "search reached the configured timeout": too broad a name
            ok.click()
            log.info("%s: name search for %r too broad for the site", self.county, name)
            return []
        out, seen = [], set()
        for _ in range(25):
            got = p.evaluate("""() => {
                const out = [];
                for (const a of document.querySelectorAll("a[id^='DocList1_GridView_Document_ctl'][id*='ButtonRow_Doc']")) {
                    const tr = a.closest('tr'); if (!tr) continue;
                    const table = tr.closest('table');
                    const head = [...(document.querySelector('#DocList1_GridView_Document tr') || table.querySelector('tr')).querySelectorAll('th,td')].map(x => x.textContent.trim().toLowerCase());
                    const c = [...tr.querySelectorAll('td')].map(td => td.textContent.trim());
                    out.push({inst: a.textContent.trim(), cells: c, head});
                }
                return out; }""")
            for r in got:
                if r["inst"] in seen:
                    continue
                seen.add(r["inst"])
                c, head = r["cells"], r["head"]
                def col(*keys, default=None):
                    for k in keys:
                        for i, h in enumerate(head):
                            if k in h and i < len(c):
                                return c[i]
                    return default
                rec = col("date", default=c[1] if len(c) > 1 else "")
                dtype = col("doc. type", "type", default=c[3] if len(c) > 3 else "")
                role = (col("party", "role", default="") or "").lower()
                other = col("cross", "other", default="") or ""
                direct = name if ("grantor" in role or role.startswith("1")) else other
                indirect = other if direct == name else name
                out.append({"instrument": r["inst"], "doc_type": dtype, "recorded": _iso(rec), "direct": direct,
                            "indirect": indirect, "town": "", "block": "", "lot": ""})
            nxt = p.query_selector("a[href*='DocList1$GridView_Document'][href*='Page$Next'], a:text-is('Next')")
            if not nxt or len(out) >= 400:
                break
            nxt.click()
            self._settle(800)
        if out and not getattr(self, "_logged_head", False):
            log.info("%s name search columns: %s", self.county, got[0]["head"] if got else None)
            self._logged_head = True
        return out

    def _ids(self, label_re, exclude=None) -> list[str]:
        self._start()
        return [i for i, n in self._types if i != "-2" and label_re.search(n) and not (exclude and exclude.search(n))]

    def _run_search(self, ids: list[str], a: date, b: date) -> None:
        p = self.page
        p.evaluate("""([ids, a, b]) => {
            const s = document.querySelector("select[name$='DocumentType']");
            for (const o of s.options) o.selected = ids.includes(o.value);
            for (const [k, v] of [['DateFrom', a], ['DateTo', b]]) {
                const el = document.querySelector(`input[name$='ACSTextBox_${k}']`); if (el) el.value = v; }
        }""", [ids, a.strftime("%m/%d/%Y"), b.strftime("%m/%d/%Y")])
        p.click("input[name$='btnSearch']")
        self._settle()      # (the page-size links re-run the search with the form's default criteria: don't use them)

    def _grid_rows(self) -> list[dict]:
        # The page copies the grid's rows into a separate scrolling table, so find rows by their Doc # links.
        return self.page.evaluate("""() => {
            const seen = new Set(), out = [];
            for (const a of document.querySelectorAll("a[id^='DocList1_GridView_Document_ctl'][id*='ButtonRow_Doc']")) {
                const tr = a.closest('tr'); if (!tr) continue;
                const c = [...tr.querySelectorAll('td')].map(td => td.textContent.trim());
                const inst = a.textContent.trim();
                if (!inst || seen.has(inst) || c.length < 5) continue;
                seen.add(inst);
                out.push({recorded: c[1], book_page: c[2], doc_type: c[3], instrument: inst});
            }
            return out;
        }""")

    def _search(self, ids, start, end) -> list[dict]:
        out = []
        for a, b in _windows(start, end, 31):
            self._run_search(ids, a, b)
            for _ in range(60):
                out += self._grid_rows()
                nxt = self.page.query_selector("a[href*='DocList1$GridView_Document'][href*='Page$Next'], a:text-is('Next')")
                if not nxt:
                    break
                nxt.click()
                self._settle(800)
        return out

    def _group(self, rows) -> list[dict]:
        out = {}
        for r in rows:
            key = r["instrument"]
            if key and key not in out:
                out[key] = {"instrument": key, "doc_type": r["doc_type"], "recorded": _iso(r["recorded"]),
                            "defendants": [], "plaintiffs": [], "town": "", "block": None, "lot": None, "street": None}
        return list(out.values())

    def lp_groups(self, start, end, fore_re, plain_re, in_rem_re):
        ids = self._ids(re.compile(r"LIS PENDENS", re.I), re.compile(r"DISCH", re.I))
        return self._group(self._search(ids, start, end)) if ids else []

    def discharge_groups(self, start, end, discharge_re):
        ids = self._ids(re.compile(r"DISCH\w*/LIS|LIS PEND.*DISCH", re.I))
        groups = self._group(self._search(ids, start, end)) if ids else []
        for g in groups:          # discharges are matched by party names, so read them from the details
            try:
                self._open(g, want_images=False)
            except Exception as e:  # noqa: BLE001
                log.warning("%s: discharge %s details failed: %s", self.county, g["instrument"], e)
                try:
                    self.page.goto(self.base, wait_until="networkidle", timeout=90000)
                except Exception:  # noqa: BLE001
                    pass
        return groups

    def doc_groups(self, label_re, start, end):
        ids = self._ids(label_re)
        return self._group(self._search(ids, start, end)) if ids else []

    # -- one document
    def _open(self, g: dict, want_images: bool = True) -> list[bytes]:
        p = self.page
        d = datetime.fromisoformat(g["recorded"]).date() if g.get("recorded") else date.today()
        ids = self._ids(re.compile("^" + re.escape(g.get("doc_type") or "") + "$")) or ["-2"]
        self._run_search(ids, d, d)
        link = None
        for _ in range(20):
            link = p.query_selector(f"a[id*='ButtonRow_Doc']:text-is('{g['instrument']}')")
            nxt = p.query_selector("a:text-is('Next')")
            if link or not nxt:
                break
            nxt.click()
            self._settle(800)
        if not link:
            raise LookupError(f"document {g['instrument']} not found on {d}")
        row_id = link.get_attribute("id") or ""
        link.click()
        self._settle()
        self._parties(g)
        if not want_images:
            return []
        self.last_error = None
        img_btn = row_id.split("_ButtonRow_")[0] + "_ImgBut"
        before = set(self.ctx.pages)
        p.click(f"[id='{img_btn}']")
        self._settle(2500)
        new = [x for x in self.ctx.pages if x not in before]
        if new:
            v = new[0]
        else:
            # After the first document the site reuses its viewer window instead of opening one; the viewer
            # page shows whichever document was last chosen, so open it directly.
            from urllib.parse import urljoin
            v = self.ctx.new_page()
            v.goto(urljoin(self.base, "ImageViewerEx.aspx"), wait_until="domcontentloaded", timeout=90000)
        v.wait_for_load_state("networkidle", timeout=90000)
        out = []
        for i in range(8):
            v.wait_for_selector("#ImageViewer1_docImage", timeout=60000)
            src = v.get_attribute("#ImageViewer1_docImage", "src") or ""
            src = re.sub(r"CNTWIDTH=\d+", "CNTWIDTH=1700", re.sub(r"CNTHEIGHT=\d+", "CNTHEIGHT=2200", src))
            r = v.request.get(requests_join(v.url, src), timeout=90000)
            if r.ok and (r.headers.get("content-type") or "").startswith("image"):
                out.append(_to_png(r.body()))
            nxt = v.query_selector("#ImageViewer1_BtnNext")
            if not nxt or len(out) >= g.get("_max_pages", 8):
                break
            nxt.click()
            v.wait_for_load_state("networkidle", timeout=90000)
            v.wait_for_timeout(800)
        v.close()
        return out

    def _parties(self, g: dict) -> None:
        p = self.page
        seen = set(g["defendants"]) | set(g["plaintiffs"])
        for page_no in range(1, 6):
            rows = p.evaluate("""() => { const t = document.getElementById('DocDetails1_GridView_GrantorGrantee');
                return t ? [...t.querySelectorAll('tr')].map(tr => [...tr.querySelectorAll('td')].map(td => td.textContent.trim()))
                    .filter(c => c.length === 2 && /Grant/.test(c[1])) : []; }""")
            for name, role in rows:
                if name and name not in seen:
                    seen.add(name)
                    # Grantor = the owner side; Grantee = the filer (lender) on a lis pendens.
                    (g["plaintiffs"] if role.lower().startswith("grantee") else g["defendants"]).append(name)
            more = p.query_selector(f"#DocDetails1_GridView_GrantorGrantee a:text-is('{page_no + 1}')")
            if not more:
                break
            more.click()
            self._settle(800)

    def pages(self, g, max_pages=8):
        self.last_error = None
        g["_max_pages"] = max_pages
        for attempt in (1, 2):
            try:
                return self._open(g)
            except Exception as e:  # noqa: BLE001
                self.last_error = f"document image ({e.__class__.__name__})"
                log.warning("%s: document %s failed (try %d): %s", self.county, g.get("instrument"), attempt, e)
                for extra in self.ctx.pages[1:]:
                    try:
                        extra.close()
                    except Exception:  # noqa: BLE001
                        pass
                try:
                    self.page.goto(self.base, wait_until="networkidle", timeout=90000)
                except Exception:  # noqa: BLE001
                    pass
        return []

    def close(self):
        try:
            self.ctx.close()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------- Kofile CountyFusion (Cumberland)
class CountyFusionAdapter(Adapter):
    """Kofile CountyFusion with a user login (Cumberland). The login comes from the CUMBERLAND_USER /
    CUMBERLAND_PASSWORD environment variables (GitHub secrets) and is never logged. Search is a framed
    EasyUI page: tick document types in the type tree, set the recorded-date range, run the search and read
    the result grid. Page images come from viewImagePNG.do once a document is open."""
    system = "Kofile CountyFusion"
    ROOT = "https://countyfusion1.kofiletech.us/countyweb/"

    def __init__(self, county_id: int, county: str, county_code: str, browser, user: str, password: str):
        self.county_id, self.county, self.code = county_id, county, county_code
        self._user, self._pw = user, password
        self.ctx = browser.new_context(viewport={"width": 1400, "height": 1000})
        self.page = self.ctx.new_page()
        self.page.on("dialog", lambda d: d.accept())
        self._types: list[tuple[str, str]] | None = None
        self._logged_in = False
        self.last_error = None

    # -- session
    def _frame(self, test_js: str):
        for f in self.page.frames:
            try:
                if f.evaluate(test_js):
                    return f
            except Exception:  # noqa: BLE001
                continue
        return None

    def _login(self):
        p = self.page
        p.goto(f"{self.ROOT}loginDisplay.action?countyname={self.code}", wait_until="networkidle", timeout=90000)
        p.fill("input[name='username']", self._user)
        p.fill("input[name='password']", self._pw)
        btns = [b for b in p.query_selector_all("button") if b.is_visible() and "login" in (b.inner_text() or "").lower()]
        (btns[0].click() if btns else p.press("input[name='password']", "Enter"))
        p.wait_for_load_state("networkidle", timeout=90000)
        p.wait_for_timeout(3000)
        body = p.frame(name="bodyframe")
        if body and "disclaimer" in body.url:
            body.click("text=Accept")
            p.wait_for_load_state("networkidle", timeout=90000)
        p.wait_for_timeout(6000)
        if not self._frame("() => !!document.getElementById('instTree')"):
            raise RuntimeError(f"{self.county}: login did not reach the search page (check the saved login)")
        self._logged_in = True

    def _search_page(self):
        if not self._logged_in or not self._frame("() => !!document.getElementById('instTree')"):
            if self._logged_in:
                body = self.page.frame(name="bodyframe")
                try:
                    body.goto(f"{self.ROOT}search/searchMain.do?defaultType=Public", wait_until="networkidle", timeout=90000)
                    self.page.wait_for_timeout(5000)
                except Exception:  # noqa: BLE001
                    pass
            if not self._frame("() => !!document.getElementById('instTree')"):
                self._login()
        tree = self._frame("() => !!document.getElementById('instTree')")
        crit = self._frame("() => typeof executeSearch === 'function' && !!document.getElementById('FROMDATE')")
        if self._types is None:
            self._types = tree.evaluate("""() => { const t = $('#instTree'); const out = [];
                for (const top of t.tree('getChildren')) { t.tree('expand', top.target); }
                for (const n of t.tree('getChildren')) { if (t.tree('isLeaf', n.target)) out.push([n.id, n.text.replace(/<[^>]+>/g,'').trim()]); }
                return out; }""")
        return tree, crit

    def doc_types(self) -> list[str]:
        self._search_page()
        return [n for _, n in self._types]

    # -- search
    def _search(self, label_re, start, end, exclude=None) -> list[dict]:
        tree, _ = self._search_page()
        codes = [c for c, n in self._types if label_re.search(n) and not (exclude and exclude.search(n))]
        if not codes:
            return []
        out = []
        for a, b in _windows(start, end, 31):
            tree, crit = self._search_page()
            tree.evaluate("""(codes) => { const t = $('#instTree');
                for (const n of t.tree('getChildren')) t.tree('uncheck', n.target);
                for (const n of t.tree('getChildren')) if (codes.includes(n.id)) t.tree('check', n.target); }""", codes)
            crit.evaluate("""([a, b]) => { $('#FROMDATE').datebox('setValue', a); $('#TODATE').datebox('setValue', b); }""",
                          [a.strftime("%m/%d/%Y"), b.strftime("%m/%d/%Y")])
            crit.evaluate("() => executeSearch()")
            seen_pages = set()
            for _ in range(200):
                html = self._result_html()
                if html is None:
                    log.info("%s: no %s results %s..%s", self.county, codes, a, b)
                    break
                rows, (pg, total) = parse_countyfusion_rows(html), self._page_of()
                out += rows
                if not pg or pg >= total or pg in seen_pages:
                    break
                seen_pages.add(pg)
                nav = self._frame("() => !!document.querySelector(\"[onclick*=\\\"navigateResults('next')\\\"]\")")
                if not nav:
                    break
                nav.evaluate("() => parent.navigateResults('next')")
                self._wait_page(pg + 1)
        return out

    def _result_html(self) -> str | None:
        """The result list's HTML once its grid has rows; None when the search found nothing."""
        for _ in range(60):
            self.page.wait_for_timeout(1000)
            f = self.page.frame(name="resultListFrame")
            if f:
                try:
                    html = f.content()
                except Exception:  # noqa: BLE001 - frame reloading
                    continue
                if "name=\"navCB\"" in html and "id=\"inst" in html:
                    return html
            r = self.page.frame(name="resultFrame")
            try:
                if r and re.search(r"Displaying 0|No (records|documents)|0 Items", r.inner_text("body"), re.I):
                    return None
            except Exception:  # noqa: BLE001
                pass
        return None

    def _page_of(self) -> tuple[int, int]:
        r = self.page.frame(name="resultFrame")
        try:
            m = re.search(r"Page (\d+) of (\d+)", r.inner_text("body"))
            return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
        except Exception:  # noqa: BLE001
            return 0, 0

    def _wait_page(self, n: int) -> None:
        for _ in range(40):
            self.page.wait_for_timeout(750)
            if self._page_of()[0] == n:
                self.page.wait_for_timeout(1500)
                return

    def name_rows(self, name: str) -> list[dict]:
        """Owner-name search over all document types since 1990."""
        tree, crit = self._search_page()
        crit = self._frame("() => !!document.querySelector('input[name=allNames]') && typeof executeSearch === 'function'") or crit
        tree.evaluate("""() => { const t = $('#instTree'); for (const n of t.tree('getRoots')) t.tree('check', n.target); }""")
        crit.evaluate("""([n, a, b]) => { const el = document.querySelector("input[name=allNames]"); if (el) el.value = n;
            const box = $("input[name=allNames]"); try { box.textbox('setValue', n); } catch (e) {}
            $('#FROMDATE').datebox('setValue', a); $('#TODATE').datebox('setValue', b); }""",
                      [name, "01/01/1990", date.today().strftime("%m/%d/%Y")])
        crit.evaluate("() => executeSearch()")
        out, seen_pages = [], set()
        for _ in range(30):
            html = self._result_html()
            if html is None:
                break
            for r in parse_countyfusion_rows(html):
                first_is_from = (r.get("type1") or "1").strip() == "1"
                out.append({"instrument": r["instrument"], "inst_id": r["inst_id"], "doc_type": r["doc_type"],
                            "recorded": _iso(r["recorded"]),
                            "direct": (r["party1"] if first_is_from else r["party2"]).split("\n")[0],
                            "indirect": (r["party2"] if first_is_from else r["party1"]).split("\n")[0],
                            "town": "", "block": "", "lot": ""})
            pg, total = self._page_of()
            if not pg or pg >= total or pg in seen_pages or len(out) >= 400:
                break
            seen_pages.add(pg)
            nav = self._frame("() => !!document.querySelector(\"[onclick*=\\\"navigateResults('next')\\\"]\")")
            if not nav:
                break
            nav.evaluate("() => parent.navigateResults('next')")
            self._wait_page(pg + 1)
        return out

    def _group(self, rows) -> list[dict]:
        out = {}
        for r in rows:
            g = out.setdefault(r["instrument"], {"instrument": r["instrument"], "inst_id": r["inst_id"], "doc_type": r["doc_type"],
                                                 "recorded": _iso(r["recorded"]), "defendants": [], "plaintiffs": [],
                                                 "town": "", "block": None, "lot": None, "street": None})
            for name in (r.get("party1") or "").split("\n"):
                name = name.strip()
                if name and name not in g["defendants"]:
                    g["defendants"].append(name)
            for name in (r.get("party2") or "").split("\n"):
                name = name.strip()
                if name and name not in g["plaintiffs"]:
                    g["plaintiffs"].append(name)
        return list(out.values())

    def lp_groups(self, start, end, fore_re, plain_re, in_rem_re):
        return self._group(self._search(re.compile(r"^LIS PENDENS", re.I), start, end, re.compile(r"DISCH|^DIS ", re.I)))

    def discharge_groups(self, start, end, discharge_re):
        return self._group(self._search(re.compile(r"DISCH\w* OF LIS PENDENS|^DIS LP", re.I), start, end))

    def doc_groups(self, label_re, start, end):
        return self._group(self._search(label_re, start, end))

    # -- one document
    def pages(self, g, max_pages=8):
        self.last_error = None
        for attempt in (1, 2):
            try:
                return self._pages(g, max_pages)
            except Exception as e:  # noqa: BLE001
                self.last_error = f"document image ({e.__class__.__name__})"
                log.warning("%s: document %s failed (try %d): %s", self.county, g.get("instrument"), attempt, e)
                self._logged_in = False
        return []

    def _direct_pages(self, inst_id: str, max_pages: int) -> list[bytes]:
        """Page images by the document's id, without opening it in the search screen (busy days span many
        result pages). Stops at the first page the server won't give."""
        out = []
        for i in range(1, max_pages + 2):
            sel = self.ctx.request.get(f"{self.ROOT}imageViewer/getPage.do?addWatermarks=false&isPreview=false"
                                       f"&instnum={inst_id}&pageNumber={i}", timeout=90000)
            r = self.ctx.request.get(f"{self.ROOT}viewImagePNG.do?ver={int(time.time() * 1000)}{i}&instnum={inst_id}"
                                     f"&isPreview=false", timeout=90000)
            body = r.body() if r.ok else b""
            if not (sel.ok and (r.headers.get("content-type") or "").startswith("image") and len(body) > 20000):
                break
            if out and body == out[-1][1]:
                break                                   # past the last page, the server repeats it
            out.append((i, body))
        # page 1 is the clerk's recording cover sheet: drop it when there are more
        pages = [b for i, b in out if i > 1] if len(out) > 1 else [b for _, b in out]
        return [_to_png(b) for b in pages[:max_pages]]

    def _pages(self, g, max_pages):
        d = datetime.fromisoformat(g["recorded"]).date() if g.get("recorded") else date.today()
        rows = self._search(re.compile("^" + re.escape(g.get("doc_type") or "") + "$", re.I), d, d)
        if not any(r["instrument"] == g["instrument"] for r in rows):
            raise LookupError(f"document {g['instrument']} not found on {d}")
        g["inst_id"] = next(r["inst_id"] for r in rows if r["instrument"] == g["instrument"])
        rl = self.page.frame(name="resultListFrame")
        # the search above leaves the grid on its last page; go back to the row's page if needed
        hit = rl.evaluate("(inst) => { const a = [...document.querySelectorAll(\"a[id^='inst']\")].find(x => x.innerText.trim() === inst); if (a) { a.click(); return true; } return false; }", g["instrument"])
        for _ in range(30):                     # the search ends on its last result page: step back to the row
            if hit:
                break
            pg, _total = self._page_of()
            nav = self._frame("() => !!document.querySelector(\"[onclick*=\\\"navigateResults('prev\"]\")")
            if not nav or pg <= 1:
                break
            nav.evaluate("() => { const a = document.querySelector(\"[onclick*=\\\"navigateResults('prev\"]\"); a.click(); }")
            self._wait_page(pg - 1)
            rl = self.page.frame(name="resultListFrame")
            hit = rl.evaluate("(inst) => { const a = [...document.querySelectorAll(\"a[id^='inst']\")].find(x => x.innerText.trim() === inst); if (a) { a.click(); return true; } return false; }", g["instrument"])
        if not hit:
            raise LookupError(f"document {g['instrument']} not found in the result pages")
        self.page.wait_for_timeout(7000)
        if self._frame("() => /^\\s*Server Error/.test(document.body.innerText)"):
            self._logged_in = False
            raise RuntimeError("the records site returned a server error for this document")
        info = self._frame("() => /Instrument Number:/.test(document.body.innerText) && /Municipality:/.test(document.body.innerText)")
        if info:
            m = re.search(r"Municipality:\s*([^\n\t]+)", info.evaluate("() => document.body.innerText"))
            if m and m.group(1).strip():
                g["town"] = m.group(1).strip().title()
        viewer = self._frame("() => typeof getNumPages === 'function'")
        n = 1
        if viewer:
            for _ in range(10):
                try:
                    n = int(viewer.evaluate("() => getNumPages()") or 0)
                except Exception:  # noqa: BLE001
                    n = 0
                if n:
                    break
                self.page.wait_for_timeout(1000)
        out = []
        inst_id = g.get("inst_id") or next((r["inst_id"] for r in rows if r["instrument"] == g["instrument"]), "")
        # Page 1 is the clerk's "Recording Information Sheet" (the clerk's own address, the return address):
        # skip it when the filing has more pages, so the property address comes from the notice itself.
        first = 2 if n > 1 else 1
        for i in range(first, min(max(n, 1), max_pages + first - 1) + 1):
            # The viewer sets the page first (getPage.do), then loads that page at full size; page=N on
            # viewImagePNG.do itself only returns an 80-pixel thumbnail.
            sel = self.ctx.request.get(f"{self.ROOT}imageViewer/getPage.do?addWatermarks=false&isPreview=false"
                                       f"&instnum={inst_id}&pageNumber={i}", timeout=90000)
            r = self.ctx.request.get(f"{self.ROOT}viewImagePNG.do?ver={int(time.time() * 1000)}{i}&instnum={inst_id}"
                                     f"&isPreview=false", timeout=90000)
            if sel.ok and r.ok and (r.headers.get("content-type") or "").startswith("image") and len(r.body()) > 20000:
                out.append(_to_png(r.body()))
            elif i == first:
                raise RuntimeError(f"page image refused ({sel.status}/{r.status}, {len(r.body())} bytes)")
        return out

    def close(self):
        try:
            self.ctx.close()
        except Exception:  # noqa: BLE001
            pass


def parse_countyfusion_rows(html: str) -> list[dict]:
    """Rows of a CountyFusion result list (docs_SearchResultList.jsp)."""
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.select("tr.datagrid-row"):
        cb, a = tr.find("input", attrs={"name": "navCB"}), tr.find("a", id=re.compile(r"^inst\d+"))
        if not cb or not a:
            continue

        def cell(f):
            td = tr.find("td", attrs={"field": str(f)})
            if not td:
                return ""
            for br in td.find_all("br"):
                br.replace_with("\n")
            return "\n".join(x.strip() for x in td.get_text().split("\n") if x.strip())
        out.append({"inst_id": cb.get("value"), "instrument": a.get_text(strip=True), "row": a["id"][4:],
                    "doc_type": cell(3), "book": cell(4), "page": cell(5), "type1": cell(6), "party1": cell(7), "party2": cell(9),
                    "recorded": cell(10)})
    return out


def requests_join(base: str, rel: str) -> str:
    from urllib.parse import urljoin
    return urljoin(base, rel)


def _to_png(data: bytes) -> bytes:
    """The viewer serves JPEG or GIF; OCR takes PNG."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.open(io.BytesIO(data)).convert("L").save(buf, "PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------- registry
NEWVISION_SITES = {
    1100: ("Mercer", "https://records.mercercounty.org/publicsearch/"),
    20: ("Salem", "https://clerkrecordsng.salemcountynj.gov/publicsearch/"),
}
UNION_ID = 15
HUDSON_ID = 10
AVENU_SITES = {19: ("Gloucester", "https://i2e.uslandrecords.com/NJ/Gloucester/D/Default.aspx")}
CUMBERLAND_ID = 6


def build_adapters(cfg: dict, browser, include_press: bool = True) -> list[Adapter]:
    from .press import PRESS_COUNTY_NAMES, PRESS_SITES
    want = cfg.get("lis_pendens_counties")
    out: list[Adapter] = []
    for cid, base in (PRESS_SITES.items() if include_press else []):
        if not want or cid in want:
            out.append(PressAdapter(cid, PRESS_COUNTY_NAMES.get(cid, str(cid)), base, browser))
    for cid, (name, base) in NEWVISION_SITES.items():
        if not want or cid in want:
            out.append(NewVisionAdapter(cid, name, base))
    if not want or UNION_ID in want:
        out.append(UnionAdapter(UNION_ID, "Union", browser))
    for cid, (name, base) in AVENU_SITES.items():
        if not want or cid in want:
            out.append(AvenuAdapter(cid, name, base, browser))
    if not want or CUMBERLAND_ID in want:
        import os
        user, pw = os.environ.get("CUMBERLAND_USER"), os.environ.get("CUMBERLAND_PASSWORD")
        if user and pw:
            out.append(CountyFusionAdapter(CUMBERLAND_ID, "Cumberland", "CumberlandNJ", browser, user, pw))
        else:
            log.info("Cumberland: no CUMBERLAND_USER/CUMBERLAND_PASSWORD set; skipping")
    if not want or HUDSON_ID in want:
        out.append(AcclaimAdapter(HUDSON_ID, "Hudson", "https://acclaim.hcnj.us/AcclaimWeb/", HUDSON_MUNIS))
    return out

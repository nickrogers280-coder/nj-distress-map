"""Allegheny County sheriff sales from the sheriff's monthly sale list PDF.

sheriffalleghenycounty.com/sheriffs-sales/ links the next sale's full property listing (a CountySuite
report, ~80 pages): sale number, case, sale type (mortgage foreclosure, tax lien, municipal lien),
status (Active / Postponed to <date> / Stayed), cost & tax bid, plaintiff, attorney, defendant, address,
municipality and the Allegheny parcel ID (block-letter-lot, e.g. 133-H-293).

Each parcel is classified with Allegheny County's own assessment class and use code (WPRDC), the same
source the Allegheny foreclosure-filings reader uses; outlines come from the county parcel layer.
"""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from datetime import datetime

from .common import Http, money
from .pa import pa_class_fields
from .pa_courts import ALLEGHENY_ASSESS, ALLEGHENY_PARCEL_PAGE, ASSESS_FIELDS, _outlines, _sql, allegheny_group

log = logging.getLogger(__name__)

PAGE = "https://sheriffalleghenycounty.com/sheriffs-sales/"
_HDR = re.compile(r"^\s*(?P<sale>\d+[A-Z]{3}\d{2})\s+(?P<case>[A-Z]{2}-\d{2}-\d{4,7})\s+(?P<type>.+?)\s{2,}(?P<status>Active|Postponed[^\d]*\d+/\d+/\d{4}|Stayed|Postponed|Sold|Cancelled|Settled|Bankruptcy|[A-Z][a-z]+(?: [a-z]+)*)\s{2,}(?P<tracts>\d+)\s+(?P<bid>\$[\d,]+\.\d\d)?")


def parid(block_lot: str) -> str | None:
    """'133-H-293' -> '0133H00293000000' (Allegheny's 16-character parcel ID)."""
    block_lot = (block_lot or "").upper()
    m = re.match(r"^\s*(\d{1,4})-([A-Z])-0*(\d{1,5})(?:-([0-9A-Z]{1,4}))?(?:-(\d{1,2}))?", block_lot or "")
    if not m:
        return None
    sub = (m.group(4) or "").rjust(4, "0") if m.group(4) else "0000"
    return f"{int(m.group(1)):04d}{m.group(2)}{int(m.group(3)):05d}{sub}{(m.group(5) or '00').rjust(2, '0')}"


def parse_list(text: str) -> list[dict]:
    m = re.search(r"Date of Sale:\s+\w+,\s+(\w+ \d{1,2}, \d{4})", text)
    sale_date = datetime.strptime(m.group(1), "%B %d, %Y").date().isoformat() if m else None
    out, cur, cols, rows = [], None, None, []
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        h = _HDR.match(line)
        if h:
            cur = {"sale_no": h.group("sale"), "case": h.group("case"), "sale_type": h.group("type").strip(),
                   "status": h.group("status").strip(), "bid": money(h.group("bid") or ""), "sale_date": sale_date}
            out.append(cur)
            i += 1
            continue
        if cur is not None and line.lstrip().startswith("Plaintiff(s):"):
            cols = [line.index(k) for k in ("Plaintiff(s):", "Attorney", "Defendant(s):", "Property", "Municipality", "Parcel/Tax ID:")]
            block = []
            j = i + 1
            while (j < len(lines) and lines[j].strip() and not lines[j].lstrip().startswith(("Comments:", "Printed:"))
                   and not _HDR.match(lines[j]) and "Case Number" not in lines[j]):
                block.append(lines[j])
                j += 1
            fields = [[] for _ in cols]
            for b in block:
                for k, c0 in enumerate(cols):
                    c1 = cols[k + 1] if k + 1 < len(cols) else None
                    seg = b[max(c0 - 1, 0): (c1 - 1) if c1 else None].strip() if len(b) > c0 - 1 else ""
                    if seg:
                        fields[k].append(seg)
            cur.update({"plaintiff": " ".join(fields[0]), "attorney": " ".join(fields[1]), "defendant": "; ".join(fields[2]),
                        "street": " ".join(x for x in fields[3] if not re.search(r",\s*PA\b", x)),
                        "city_line": next((x for x in fields[3] if re.search(r",\s*PA\b", x)), ""),
                        "muni": " ".join(fields[4]), "parcel": (fields[5][0] if fields[5] else "").strip()})
            i = j
            continue
        i += 1
    for e in out:
        st = e["status"]
        pm = re.search(r"(\d+)/(\d+)/(\d{4})", st)
        if pm:
            e["sale_date"] = f"{pm.group(3)}-{int(pm.group(1)):02d}-{int(pm.group(2)):02d}"
            e["status"] = "Postponed"
    return out


def _street(s: str) -> str:
    """'5631 BAUM BOULEVARD - 8TH WARD - COMMERCIAL 5607 BAUM BLVD - ...' -> '5631 Baum Boulevard' (first tract)."""
    s = re.split(r"\s+-\s+|\s*\(", s.strip())[0]
    return re.sub(r"\s+", " ", s).title()


def latest_list_url(http: Http) -> str | None:
    html = http.get(PAGE).text
    urls = re.findall(r'href="([^"]+Sale-List[^"]*\.pdf)"', html, re.I)
    return urls[-1] if urls else None


def run() -> dict:
    http = Http(delay=0.2, timeout=180)
    # This site turns away clients that claim to be a browser; identify the tracker plainly instead.
    http.s.headers["User-Agent"] = "NJ-Distress-Tracker/1.0 (+https://nickrogers280-coder.github.io/nj-distress-map/)"
    errors: dict[str, str] = {}
    try:
        url = latest_list_url(http)
        if not url:
            r = http.s.get(PAGE, timeout=60)
            t = re.search(r"<title>([^<]*)", r.text, re.I)
            return {"properties": [], "seen": 0, "errors": {"Allegheny sheriff": f"No sale list linked on the sheriff's page "
                    f"(HTTP {r.status_code}, {len(r.text)} bytes, title {t.group(1).strip()[:80] if t else '-'!r})"}}
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            f.write(http.get(url).content)
            f.flush()
            text = subprocess.run(["pdftotext", "-layout", f.name, "-"], capture_output=True, text=True, timeout=180).stdout
    except Exception as e:  # noqa: BLE001
        return {"properties": [], "seen": 0, "errors": {"Allegheny sheriff": str(e)[:200]}}
    entries = [e for e in parse_list(text) if not re.match(r"Stayed|Sold|Cancel|Settled", e["status"], re.I)]
    pids = sorted({p for p in (parid(e.get("parcel", "")) for e in entries) if p})
    assess: dict[str, dict] = {}
    cols = ", ".join(f'"{c}"' for c in ASSESS_FIELDS)
    try:
        for i in range(0, len(pids), 300):
            chunk = ",".join(f"'{p}'" for p in pids[i:i + 300])
            for a in _sql(http, f'SELECT {cols} FROM "{ALLEGHENY_ASSESS}" WHERE "PARID" IN ({chunk})'):
                assess[a["PARID"]] = a
    except Exception as e:  # noqa: BLE001
        errors["Allegheny assessments"] = str(e)[:200]
    props = []
    for e in entries:
        pid = parid(e.get("parcel", ""))
        a = assess.get(pid or "")
        if not a:
            continue
        grp = allegheny_group(a)
        if not grp:
            continue
        cm = re.match(r"(.+?),\s*PA\s*(\d{5})?", e.get("city_line") or "")
        tax = re.search(r"Tax Lien|Municipal Lien", e["sale_type"], re.I)
        p = {
            "property_id": f"pa:alle:{e['case']}", "state": "PA", "category": "target",
            "category_reason": f"Allegheny County class {a.get('CLASSDESC', '').title()} · {a.get('USEDESC', '').title()}",
            **pa_class_fields(grp, a.get("CLASSDESC"), a.get("USEDESC"), "Allegheny County assessment class / use code"),
            "county": "Allegheny", "muni": (e.get("muni") or "").title(), "street": _street(e.get("street") or ""),
            "city": (cm.group(1) if cm else "").upper(), "zip": (cm.group(2) or "") if cm else "",
            "sale_date": e["sale_date"], "latest_status": "Scheduled" if e["status"] == "Active" else e["status"],
            "status_history": [["Scheduled" if e["status"] == "Active" else e["status"], e["sale_date"]]],
            "sheriff_number": e["sale_no"], "docket": e["case"], "plaintiff": e.get("plaintiff"), "defendant": e.get("defendant"),
            "attorney": e.get("attorney"), "upset": e.get("bid"), "sale_kind": e["sale_type"] if tax else None,
            "parcel_id": pid, "parcel_url": ALLEGHENY_PARCEL_PAGE + pid,
            "owner_type": (a.get("OWNERDESC") or "").title() or None,
            "net_value": a.get("FAIRMARKETTOTAL"), "value_label": "Fair market value (county)",
            "land_val": a.get("FAIRMARKETLAND"), "imprvt_val": a.get("FAIRMARKETBUILDING"),
            "yr_constr": a.get("YEARBLT") or None,
            "calc_acre": round(a["LOTAREA"] / 43560, 3) if a.get("LOTAREA") else None,
            "bldg_desc": " · ".join(x for x in [(a.get("USEDESC") or "").title(),
                                                f"{int(a['FINISHEDLIVINGAREA']):,} SF" if a.get("FINISHEDLIVINGAREA") else ""] if x),
            "source": "Allegheny County Sheriff (monthly sale list)", "list_url": PAGE, "detail_url": url,
        }
        props.append({k: v for k, v in p.items() if v not in (None, "")} | {"pa_group": p["pa_group"]})
    _outlines(http, props, errors)
    return {"properties": props, "seen": len(entries), "errors": errors}

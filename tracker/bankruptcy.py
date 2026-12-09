"""Owner bankruptcies from the U.S. Bankruptcy Court for the District of New Jersey.

Two free sources:
  * the court's own RSS feed (every docket entry of the last day or so, with the case number,
    debtor and chapter). Read at every run, it builds a list of every active NJ case, and new
    petitions are caught the day they're filed.
  * CourtListener's federal-court search (RECAP) for older cases, when a CourtListener API token
    is set as the COURTLISTENER_TOKEN secret (free account); without it this part is skipped.

PACER itself charges per page, so it isn't used. For each company that owns a tracked distressed property
(sheriff sale, open lis pendens or open tax lien), look for a New Jersey bankruptcy case in that
exact name filed since 2018. A filing stays the sheriff sale and changes who controls a sale:
the trustee or debtor-in-possession, not the lender.

Coverage is what CourtListener has indexed, which is most but not all NJ bankruptcy cases; the
panel says so.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

from .db import DB
from .parcels import looks_like_entity

log = logging.getLogger(__name__)

API = "https://www.courtlistener.com/api/rest/v4/search/"
SCHEMA = """
CREATE TABLE IF NOT EXISTS bk_checks (name TEXT PRIMARY KEY, checked TEXT, hits INTEGER);
CREATE TABLE IF NOT EXISTS njb_cases (case_number TEXT PRIMARY KEY, name TEXT, norm TEXT, chapter TEXT, url TEXT,
    petition_date TEXT, first_seen TEXT, last_seen TEXT, last_entry TEXT);
CREATE INDEX IF NOT EXISTS njb_cases_norm ON njb_cases(norm);
CREATE TABLE IF NOT EXISTS bankruptcies (
    name TEXT, case_name TEXT, docket_number TEXT, date_filed TEXT, chapter TEXT, court TEXT, url TEXT,
    date_terminated TEXT, PRIMARY KEY (name, docket_number)
);
"""
_SUFFIX = re.compile(r"\b(L\.?L\.?C|INC|CORP(ORATION)?|CO|COMPANY|LTD|L\.?P|LLP|PLLC|THE|A NEW JERSEY|NJ|LIMITED LIABILITY)\b\.?", re.I)


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^A-Z0-9 ]", " ", _SUFFIX.sub(" ", (name or "").upper()))).strip()


def owner_names(db: DB) -> list[str]:
    """Companies that own a tracked property that's still in play."""
    names: set[str] = set()
    q = [("SELECT defendant FROM listings WHERE (is_open=1) AND category='target'", "defendant"),
         ("SELECT parties FROM lis_pendens WHERE status='pending' AND category='target'", "parties"),
         ("SELECT owner FROM tax_liens WHERE status='open' AND category='target'", "owner")]
    for sql, kind in q:
        try:
            rows = db.conn.execute(sql).fetchall()
        except Exception:  # noqa: BLE001 - table not there yet
            continue
        for (v,) in rows:
            if not v:
                continue
            if kind == "parties":
                try:
                    cands = (json.loads(v) or {}).get("defendants") or []
                except (ValueError, AttributeError):
                    cands = [v]
            else:
                cands = re.split(r";|\bAND\b|,\s*(?=[A-Z][A-Z ]+(?:LLC|INC|CORP))", v)
            for c in cands:
                c = c.strip(" ,.")
                if c and looks_like_entity(c) and len(norm(c)) >= 4:
                    names.add(c)
    return sorted(names)


def properties_of(db: DB, name: str) -> list[str]:
    like = f"%{name}%"
    out = []
    for sql in ("SELECT property_id FROM listings WHERE defendant LIKE ? AND category='target'",
                "SELECT property_id FROM lis_pendens WHERE parties LIKE ? AND category='target'",
                "SELECT property_id FROM tax_liens WHERE owner LIKE ? AND category='target'"):
        try:
            out += [r[0] for r in db.conn.execute(sql, (like,))]
        except Exception:  # noqa: BLE001
            pass
    return out


def search(name: str, session=None, since: str = "2018-01-01") -> list[dict]:
    import requests
    s = session or requests.Session()
    headers = {"User-Agent": "NJ-Distress-Tracker/1.0 (public records research)"}
    if os.environ.get("COURTLISTENER_TOKEN"):
        headers["Authorization"] = f"Token {os.environ['COURTLISTENER_TOKEN']}"
    params = {"type": "r", "court": "njb", "q": f'caseName:("{norm(name)}")', "filed_after": since, "order_by": "dateFiled desc"}
    r = s.get(API, params=params, headers=headers, timeout=60)
    r.raise_for_status()
    out = []
    want = norm(name)
    for res in r.json().get("results", []):
        cn = res.get("caseName") or res.get("case_name") or ""
        # The debtor's own name, not a creditor's adversary case that mentions it.
        debtor = re.split(r"\s+v\.?\s+|\s+vs\.?\s+", cn, flags=re.I)[0]
        if norm(debtor) != want and not norm(debtor).startswith(want + " "):
            continue
        out.append({"case_name": cn, "docket_number": res.get("docketNumber") or res.get("docket_number"),
                    "date_filed": res.get("dateFiled") or res.get("date_filed"),
                    "chapter": str(res.get("chapter") or ""), "court": res.get("court_id") or "njb",
                    "url": "https://www.courtlistener.com" + (res.get("docket_absolute_url") or res.get("absolute_url") or ""),
                    "date_terminated": res.get("dateTerminated") or res.get("date_terminated")})
    return out


RSS = "https://ecf.njb.uscourts.gov/cgi-bin/rss_outside.pl"


def ingest_rss(db: DB, session=None, xml: str | None = None) -> dict:
    """Store every case the court's feed mentions; note petition dates."""
    import html as _html
    db.conn.executescript(SCHEMA)
    if xml is None:
        import requests
        s = session or requests.Session()
        xml = s.get(RSS, headers={"User-Agent": "NJ-Distress-Tracker/1.0 (public records research)"}, timeout=90).text
    ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    n = new = 0
    for it in re.findall(r"<item>(.*?)</item>", xml, re.S):
        title = _html.unescape(re.sub(r"\s+", " ", (re.search(r"<title>(.*?)</title>", it, re.S) or [None, ""])[1])).strip()
        m = re.match(r"(\d{2}-\d{4,6})-?\s+(.+)", title)
        if not m:
            continue
        case, name = m.group(1), m.group(2).strip()
        desc = _html.unescape((re.search(r"<description>(.*?)</description>", it, re.S) or [None, ""])[1])
        chap = (re.search(r"Chapter:\s*(\d+)", desc) or [None, ""])[1]
        entry = (re.search(r"\[([^\]]+)\]", desc) or [None, ""])[1]
        link = (re.search(r"<link>(.*?)</link>", it) or [None, ""])[1]
        pub = (re.search(r"<pubDate>(.*?)</pubDate>", it) or [None, ""])[1]
        try:
            day = datetime.strptime(pub[5:16], "%d %b %Y").date().isoformat()
        except ValueError:
            day = ts[:10]
        petition = day if re.search(r"Voluntary Petition|Involuntary Petition", entry, re.I) else None
        cur = db.conn.execute("SELECT petition_date FROM njb_cases WHERE case_number=?", (case,)).fetchone()
        if cur is None:
            new += 1
            db.conn.execute("INSERT INTO njb_cases VALUES (?,?,?,?,?,?,?,?,?)",
                            (case, name, norm(name), chap, link, petition, ts, ts, entry))
        else:
            db.conn.execute("UPDATE njb_cases SET last_seen=?, last_entry=?, chapter=COALESCE(NULLIF(?,''),chapter), "
                            "petition_date=COALESCE(petition_date, ?) WHERE case_number=?", (ts, entry, chap, petition, case))
        n += 1
    db.commit()
    return {"items": n, "new_cases": new}


def match_rss(db: DB, names: list[str], today: date) -> int:
    """Owners whose exact (normalised) name is a debtor in a case the feed has shown."""
    found = 0
    for n in names:
        for c in db.conn.execute("SELECT * FROM njb_cases WHERE norm=?", (norm(n),)).fetchall():
            new = db.conn.execute("SELECT 1 FROM bankruptcies WHERE name=? AND docket_number=?", (n, c["case_number"])).fetchone() is None
            db.conn.execute("INSERT OR REPLACE INTO bankruptcies VALUES (?,?,?,?,?,?,?,?)",
                            (n, c["name"], c["case_number"], c["petition_date"], c["chapter"], "njb", c["url"], None))
            if new:
                found += 1
                for pid in properties_of(db, n):
                    db.add_event(pid, datetime.now(timezone.utc).replace(microsecond=0).isoformat(), "bankruptcy", None,
                                 f"{c['name']} ({c['case_number']}, Chapter {c['chapter']})")
    db.commit()
    return found


def run(cfg: dict, db: DB, session=None, today: date | None = None, limit: int | None = None) -> dict:
    db.conn.executescript(SCHEMA)
    rss = {}
    try:
        rss = ingest_rss(db, session)
    except Exception as e:  # noqa: BLE001
        log.warning("Bankruptcy court feed failed: %s", e)
    rss["matched"] = match_rss(db, owner_names(db), today or datetime.now(timezone.utc).date())
    if not os.environ.get("COURTLISTENER_TOKEN"):
        return {"rss": rss, "courtlistener": "skipped (no COURTLISTENER_TOKEN)"}
    today = today or datetime.now(timezone.utc).date()
    recheck = (today - timedelta(days=int(cfg.get("bankruptcy_recheck_days", 14)))).isoformat()
    limit = int(limit or cfg.get("bankruptcy_checks_per_run", 150))
    names = owner_names(db)
    due = [n for n in names if (db.conn.execute("SELECT checked FROM bk_checks WHERE name=?", (n,)).fetchone() or [""])[0] < recheck]
    stats = {"owners": len(names), "checked": 0, "found": 0, "errors": 0, "rss": rss}
    for n in due[:limit]:
        try:
            hits = search(n, session)
        except Exception as e:  # noqa: BLE001
            stats["errors"] += 1
            log.warning("Bankruptcy search for %r failed: %s", n, e)
            if stats["errors"] >= 5:
                break
            continue
        for h in hits:
            new = db.conn.execute("SELECT 1 FROM bankruptcies WHERE name=? AND docket_number=?", (n, h["docket_number"])).fetchone() is None
            db.conn.execute("INSERT OR REPLACE INTO bankruptcies VALUES (?,?,?,?,?,?,?,?)",
                            (n, h["case_name"], h["docket_number"], h["date_filed"], h["chapter"], h["court"], h["url"],
                             h["date_terminated"]))
            if new and (h["date_filed"] or "") >= (today - timedelta(days=60)).isoformat():
                for pid in properties_of(db, n):
                    db.add_event(pid, datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
                                 "bankruptcy", None, f"{h['case_name']} ({h['docket_number']})")
            stats["found"] += 1
        db.conn.execute("INSERT OR REPLACE INTO bk_checks VALUES (?,?,?)", (n, today.isoformat(), len(hits)))
        db.commit()
        stats["checked"] += 1
        time.sleep(float(cfg.get("bankruptcy_delay_seconds", 1.0)))
    return stats


def by_owner(db: DB) -> dict[str, list[dict]]:
    """normalised owner name -> its cases, for the export."""
    try:
        rows = db.conn.execute("SELECT * FROM bankruptcies ORDER BY date_filed DESC").fetchall()
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, list[dict]] = {}
    for r in rows:
        out.setdefault(norm(r["name"]), []).append(dict(r))
    return out

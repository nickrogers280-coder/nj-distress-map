"""Municipal tax sale certificates on commercial lots, from the county clerks' records.

When an owner stops paying property taxes, the town sells a tax sale certificate (a lien) at its
annual tax sale and the certificate is recorded with the county clerk. Two years on, the holder
can foreclose. An unredeemed certificate on a 4A/4B/4C lot is an early distress signal, often
before any lender files a lis pendens.

Flow per connected county (same readers as the lis pendens, tracker/clerks.py):
  index certificates and redemptions/cancellations since `tax_liens_since` (a few months further
  back each run) -> drop certificates a later redemption names -> read the rest (the index's
  block/lot when it has one, else page 1 of the certificate) -> keep only certificates whose
  block/lot is a 4A/4B/4C parcel.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone

from .db import DB
from .parcels import ParcelClient, looks_like_entity, parse_block_lot

log = logging.getLogger(__name__)

TSC_RE = re.compile(r"^\s*TAX SALE CERT(IFICATE)?\b(?!.*(CANCEL|DISCH|REDEM|ASSIGN))|^\s*TAX SALE CERTIFICATE\s*-\s*MUNICIPAL", re.I)
REDEEM_RE = re.compile(r"REDEMPTION|CANCEL+(ED|ATION)?\b.*TAX SALE|TAX SALE.*CANCEL|DISCHARGE OF TAX SALE|CANCEL TAX SALE", re.I)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tsc_index (
    county_id INTEGER, instrument TEXT, doc_type TEXT, recorded TEXT, defendants TEXT, plaintiffs TEXT,
    town TEXT, block TEXT, lot TEXT, street TEXT, extra TEXT, priority INTEGER DEFAULT 0,
    status TEXT DEFAULT 'queued',            -- queued | read | redeemed
    redeemed_on TEXT, seen TEXT, PRIMARY KEY (county_id, instrument)
);
CREATE TABLE IF NOT EXISTS tsc_redemption (county_id INTEGER, instrument TEXT, recorded TEXT, defendants TEXT,
    plaintiffs TEXT, PRIMARY KEY (county_id, instrument));
CREATE TABLE IF NOT EXISTS tsc_scan (county_id INTEGER PRIMARY KEY, checked_through TEXT, back_through TEXT);
CREATE TABLE IF NOT EXISTS tax_liens (
    property_id TEXT PRIMARY KEY,            -- tsc:<county_id>:<instrument>
    county_id INTEGER, county TEXT, instrument TEXT, recorded TEXT, doc_type TEXT,
    holder TEXT, owner TEXT, parties TEXT, cert_number TEXT, amount REAL, sale_date TEXT,
    status TEXT, status_date TEXT,
    street TEXT, city TEXT, muni TEXT, block TEXT, lot TEXT, qual TEXT, pams_pin TEXT, match_method TEXT,
    prop_class TEXT, class_label TEXT, net_value REAL, land_val REAL, imprvt_val REAL, last_yr_tax REAL,
    bldg_desc TEXT, land_desc TEXT, calc_acre REAL, yr_constr TEXT, last_sale_price REAL, last_sale_date TEXT,
    prop_loc TEXT, category TEXT, category_reason TEXT, lat REAL, lon REAL, geo_source TEXT,
    pages_read INTEGER, first_seen TEXT, baseline INTEGER DEFAULT 0
);
"""


def ensure_tables(db: DB) -> None:
    db.conn.executescript(SCHEMA)
    db.commit()


def _windows_back(cur: date, since: date, days: int) -> tuple[date, date] | None:
    if cur <= since:
        return None
    return max(since, cur - timedelta(days=days)), cur - timedelta(days=1)


_TOWN = re.compile(r"TOWNSHIP|CITY OF|\bCITY\b|BOROUGH|TOWN OF|VILLAGE|MUNICIPAL|TAX COLLECTOR|\bTWP\b|\bBORO\b", re.I)
_HOLDER = re.compile(r"TRUST|FUND|CAPITAL|\bCAP\b|LIEN|BANK|CUST(ODIAN)?\b|\bCUST FOR\b|TOWER|MTAG|WSFS|FIG\b|TLOA|EBURY|"
                     r"BADGER|ACTLIEN|CRESTAR|ALTERNA|FIRSTRUST|US BANK", re.I)


def _parties(g: dict) -> tuple[str | None, str | None]:
    """(holder, owner). Clerks that split the parties put the certificate buyer on the 'to' side
    (plaintiffs here) and the owner with the town on the other; otherwise tell them apart by name."""
    defs = [n for n in g.get("defendants") or [] if not _TOWN.search(n)]
    pls = [n for n in g.get("plaintiffs") or [] if not _TOWN.search(n)]
    town = [n for n in (g.get("defendants") or []) + (g.get("plaintiffs") or []) if _TOWN.search(n)]
    if pls and defs:
        return pls[0], defs[0]
    names = pls + defs
    holders = [n for n in names if _HOLDER.search(n)]
    owners = [n for n in names if n not in holders]
    return (holders[0] if holders else (town[0] if town else None), owners[0] if owners else None)


def priority(g: dict) -> int:
    _, owner = _parties(g)
    p = 4 if owner and looks_like_entity(owner) else 0
    return p + (1 if g.get("block") and g.get("lot") else 0)


def _store(db: DB, cid: int, groups: list[dict], ts: str) -> int:
    n = 0
    for g in groups:
        extra = {k: g[k] for k in ("doc_id", "viewer", "inst_id") if g.get(k)}
        n += db.conn.execute(
            """INSERT OR IGNORE INTO tsc_index (county_id, instrument, doc_type, recorded, defendants, plaintiffs, town,
               block, lot, street, extra, priority, seen) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cid, g["instrument"], g.get("doc_type"), g.get("recorded"), json.dumps(g.get("defendants") or []),
             json.dumps(g.get("plaintiffs") or []), g.get("town"), g.get("block"), g.get("lot"), g.get("street"),
             json.dumps(extra), priority(g), ts)).rowcount
    return n


def apply_redemptions(db: DB, cid: int) -> int:
    """A redemption or cancellation names the same parties (and usually the same lot): the lien is paid off."""
    from .contacts import same_party
    reds = db.conn.execute("SELECT recorded, defendants, plaintiffs FROM tsc_redemption WHERE county_id=?", (cid,)).fetchall()
    key = lambda name: re.sub(r"[^A-Z0-9]", "", (name or "").upper())[:6]
    by_key: dict[str, list] = {}
    for r in reds:
        for nm in json.loads(r["defendants"]) + json.loads(r["plaintiffs"]):
            by_key.setdefault(key(nm), []).append(r)
    n = 0
    for c in db.conn.execute("SELECT instrument, recorded, defendants, plaintiffs FROM tsc_index "
                             "WHERE county_id=? AND status!='redeemed'", (cid,)).fetchall():
        names = json.loads(c["defendants"]) + json.loads(c["plaintiffs"])
        holder, owner = _parties({"defendants": json.loads(c["defendants"]), "plaintiffs": json.loads(c["plaintiffs"])})
        for r in {id(x): x for nm in names for x in by_key.get(key(nm), [])}.values():
            if (r["recorded"] or "") < (c["recorded"] or ""):
                continue
            rn = json.loads(r["defendants"]) + json.loads(r["plaintiffs"])
            if owner and any(same_party(owner, x) for x in rn) and (not holder or any(same_party(holder, x) for x in rn)):
                n += db.conn.execute("UPDATE tsc_index SET status='redeemed', redeemed_on=? WHERE county_id=? AND instrument=?",
                                     (r["recorded"], cid, c["instrument"])).rowcount
                db.conn.execute("UPDATE tax_liens SET status='redeemed', status_date=? WHERE county_id=? AND instrument=? "
                                "AND status='open'", (r["recorded"], cid, c["instrument"]))
                break
    db.commit()
    return n


_AMOUNT = re.compile(r"(?:sum|amount|total)[^$\d]{0,40}\$?\s*([\d,]{2,9}\.\d{2})", re.I)
_CERT = re.compile(r"CERTIFICATE\s*(?:NO\.?|NUMBER|#)\s*[:.]?\s*([A-Z0-9][A-Z0-9\-/]{1,15})", re.I)
_SALE = re.compile(r"(?:sale (?:was )?held|sold (?:at|on)|tax sale (?:of|on|held))[^0-9A-Z]{0,20}"
                   r"((?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}/\d{1,2}/\d{4})", re.I)


def read_certificate(text: str) -> dict:
    out = {}
    m = _AMOUNT.search(text or "")
    if m:
        try:
            out["amount"] = float(m.group(1).replace(",", ""))
        except ValueError:
            pass
    m = _CERT.search(text or "")
    if m:
        out["cert_number"] = m.group(1)
    m = _SALE.search(text or "")
    if m:
        out["sale_date_text"] = m.group(1)
    b, l, q = parse_block_lot(text)
    if b:
        out.update({"block": b, "lot": l, "qual": q})
    loc = re.search(r"(?:commonly known as|located at|property address|street address)[:\s]+([0-9][^\n,;]{3,60})", text or "", re.I)
    if loc:
        out["street"] = loc.group(1).strip()
    return out


def process(cfg: dict, ad, parcels: ParcelClient, cid: int, cname: str, g: dict, geocoder=None) -> dict:
    from .lispendens import lp_category
    from .pipeline import _enrich, locate
    from .press import ocr_png
    holder, owner = _parties(g)
    rec = {"property_id": f"tsc:{cid}:{g['instrument']}", "county_id": cid, "county": cname, "instrument": g["instrument"],
           "recorded": g.get("recorded"), "doc_type": g.get("doc_type"), "holder": holder, "owner": owner,
           "parties": json.dumps({"defendants": g.get("defendants"), "plaintiffs": g.get("plaintiffs")}),
           "status": "open", "street": g.get("street"), "city": (g.get("town") or "").title(), "pages_read": 0}
    info = {}
    # Most of these clerks index the block and lot: then the tax map decides without opening the document.
    if not (g.get("block") and g.get("lot")) or cfg.get("tax_liens_read_amounts", False):
        pngs = ad.pages(g, 2) if hasattr(ad, "pages") else []
        text = "\n".join(ocr_png(p) for p in pngs)
        rec["pages_read"] = len(pngs)
        info = read_certificate(text)
    rec.update({k: info[k] for k in ("amount", "cert_number") if k in info})
    rec["sale_date"] = info.get("sale_date_text")
    block = g.get("block") or info.get("block")
    lot = next(iter((g.get("lot") or info.get("lot") or "").split()), None)   # '2 QFARM' -> '2' (qualifier)
    rec["street"] = rec["street"] or info.get("street")
    rec["parcel_text"] = f"Block {block} Lot {lot}" if block and lot else None
    _enrich(rec, parcels, cname)
    rec["kind"] = "foreclosure"         # lp_category's own non-foreclosure check doesn't apply here
    rec["category"], rec["category_reason"] = lp_category(rec, cfg)
    rec["category_reason"] = rec["category_reason"].replace("lis pendens are", "tax liens are")
    if rec["category"] == "target":
        locate(rec, parcels, geocoder)
    return rec


def save(db: DB, rec: dict) -> None:
    cols = [r[1] for r in db.conn.execute("PRAGMA table_info(tax_liens)")]
    keys = [k for k in rec if k in cols]
    db.conn.execute(f"INSERT OR REPLACE INTO tax_liens ({','.join(keys)}) VALUES ({','.join('?' * len(keys))})",
                    [rec[k] for k in keys])


def r_index_has_lots(db: DB, cid: int) -> bool:
    """Does this county's index carry block/lot (so no documents need opening)?"""
    n, with_lot = db.conn.execute("SELECT COUNT(*), SUM(block IS NOT NULL AND lot IS NOT NULL) FROM tsc_index WHERE county_id=?",
                                  (cid,)).fetchone()
    return bool(n) and (with_lot or 0) / n > 0.8


def run(cfg: dict, db: DB, adapters: list, parcels: ParcelClient, geocoder=None, today: date | None = None,
        cap: int | None = None, deadline: float | None = None) -> dict:
    ensure_tables(db)
    today = today or datetime.now(timezone.utc).date()
    since = date.fromisoformat(str(cfg.get("tax_liens_since", "2020-01-01")))
    back_days = int(cfg.get("tax_liens_backfill_days_per_run", 120))
    cap = int(cap or cfg.get("max_tax_liens_per_county", 25))
    ts = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    stats = {"by_county": {}, "errors": {}}
    for ad in adapters:
        cid, cname = ad.county_id, ad.county
        cs = stats["by_county"][cname] = {"new": 0, "read": 0, "tracked": 0, "redeemed": 0}
        row = db.conn.execute("SELECT checked_through, back_through FROM tsc_scan WHERE county_id=?", (cid,)).fetchone()
        fwd_start = (date.fromisoformat(row[0]) - timedelta(days=30)) if row else today - timedelta(days=back_days)
        back_to = date.fromisoformat(row[1]) if row and row[1] else fwd_start
        windows = [(fwd_start, today)]
        w = _windows_back(back_to, since, back_days)
        if w:
            windows.append(w)
        try:
            for a, b in windows:
                cs["new"] += _store(db, cid, ad.doc_groups(TSC_RE, a, b), ts)
                for r in ad.doc_groups(REDEEM_RE, a, b):
                    db.conn.execute("INSERT OR IGNORE INTO tsc_redemption VALUES (?,?,?,?,?)",
                                    (cid, r["instrument"], r.get("recorded"), json.dumps(r.get("defendants") or []),
                                     json.dumps(r.get("plaintiffs") or [])))
                db.commit()
            db.conn.execute("INSERT OR REPLACE INTO tsc_scan VALUES (?,?,?)",
                            (cid, today.isoformat(), (w[0] if w else back_to).isoformat()))
            db.commit()
            cs["redeemed"] = apply_redemptions(db, cid)
        except Exception as e:  # noqa: BLE001
            log.exception("%s: tax sale certificate search failed", cname)
            stats["errors"][cname] = str(e)[:200]
            continue
        queue = db.conn.execute("SELECT * FROM tsc_index WHERE county_id=? AND status='queued' "
                                "ORDER BY priority DESC, recorded DESC", (cid,)).fetchall()
        county_cap = cap * 6 if r_index_has_lots(db, cid) else cap
        image_fails = 0
        for r in queue:
            if cs["read"] >= county_cap or (deadline and time.time() > deadline):
                break
            g = {k: r[k] for k in ("instrument", "doc_type", "recorded", "town", "block", "lot", "street")}
            g["defendants"], g["plaintiffs"] = json.loads(r["defendants"]), json.loads(r["plaintiffs"])
            g.update(json.loads(r["extra"] or "{}"))
            try:
                rec = process(cfg, ad, parcels, cid, cname, g, geocoder)
            except Exception as e:  # noqa: BLE001
                log.exception("%s: certificate %s failed", cname, g["instrument"])
                stats["errors"][f"{cname} {g['instrument']}"] = str(e)[:200]
                continue
            if not rec.get("pages_read") and getattr(ad, "last_error", None) and not (g.get("block") and g.get("lot")):
                image_fails += 1          # the clerk's image server failed: stays queued for a later run
                if image_fails >= 3:
                    stats["errors"][f"{cname} images"] = str(ad.last_error)[:200]
                    break
                continue
            image_fails = 0
            old = (g.get("recorded") or "") < (today - timedelta(days=30)).isoformat()
            rec.update({"first_seen": ts, "baseline": int(old)})
            save(db, rec)
            db.conn.execute("UPDATE tsc_index SET status='read' WHERE county_id=? AND instrument=?", (cid, g["instrument"]))
            cs["read"] += 1
            if rec["category"] == "target":
                cs["tracked"] += 1
                if not old:
                    db.add_event(rec["property_id"], ts, "tax_lien", None, rec.get("holder"))
            db.commit()
        cs["queued"] = db.conn.execute("SELECT COUNT(*) FROM tsc_index WHERE county_id=? AND status='queued'", (cid,)).fetchone()[0]
    return stats

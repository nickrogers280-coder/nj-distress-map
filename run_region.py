"""Out-of-state distressed commercial property: Connecticut, Pennsylvania, New York State (not NYC),
Massachusetts, Delaware and Maryland.

    python run_region.py                 # all states
    python run_region.py --states ct     # one state
    python run_region.py --no-email
"""
from __future__ import annotations

import argparse
import html as H
import logging
import os
import sys
from pathlib import Path

from tracker.region import store
from tracker.region.common import Http, geocode

ROOT = Path(__file__).parent
log = logging.getLogger("region")
STATE_NAMES = {"CT": "Connecticut", "PA": "Pennsylvania", "NY": "New York", "MA": "Massachusetts", "DE": "Delaware", "MD": "Maryland"}
SITE = "https://nickrogers280-coder.github.io/nj-distress-map/"


def sources():
    from tracker.region import ct, pa, pa_b4a, pa_countysuite, pa_courts, pa_delco, pa_allegheny_sheriff, pa_notices, pa_lists, pa_reo, pa_tax, pa_taxclaim
    from tracker.region import ct_tax
    # ct_judicial (CT Judicial Branch pending foreclosure sales) is OFF: the Judicial Branch's website terms
    # (jud.ct.gov/terms.htm) prohibit automated extraction except under its paid data license
    # (jud.ct.gov/publicdata, Civil Database daily download). Re-enable only under that license.
    out = {"CT": [("ct_tax_sales", ct_tax.run)],
           # pa_bid4assets is OFF (Dec 18): Bid4Assets' edge refuses non-browser clients (403), so reading it
           # would mean impersonating a browser to get past a bot block. Re-enable only with Bid4Assets' permission.
           "PA": [("pa_civilview", pa.run), ("pa_countysuite", pa_countysuite.run),
                  ("pa_courts", pa_courts.run), ("pa_delco", pa_delco.run),
                  ("pa_allegheny_sheriff", pa_allegheny_sheriff.run), ("pa_notices", pa_notices.run), ("pa_lists", pa_lists.run),
                  ("pa_reo", pa_reo.run), ("pa_tax", pa_tax.run), ("pa_taxclaim", pa_taxclaim.run)]}
    from tracker.region import ma, ny, ny_tax
    out["NY"] = [("ny_notices", ny.run), ("ny_tax", ny_tax.run)]
    out["MA"] = [("ma_notices", ma.run)]
    from tracker.region import de, md
    out["DE"] = [("de_civilview", de.run)]
    out["MD"] = [("md_auctions", md.run)]
    return out


def fill_locations(props: list[dict], state: str, http: Http) -> int:
    n = 0
    for p in props:
        if p.get("lat") is None and p.get("street"):
            ll = geocode(http, p["street"], p.get("city") or p.get("muni") or "", state, p.get("zip") or "")
            if ll:
                p["lat"], p["lon"], p["geo_source"] = ll[0], ll[1], "address"
                n += 1
    return n


def email_html(alerts: list[dict]) -> str:
    rows = []
    label = {"new": "New", "sale_date": "New sale date", "status": "Status", "judgment": "Judgment", "upset": "Upset",
             "closed": "Off the list", "relisted": "Back on the list"}
    for a in alerts:
        p = a["prop"]
        if p.get("category") != "target" and a["kind"] != "new":
            continue
        money = lambda v: f"${float(v):,.0f}" if v not in (None, "") else "—"
        change = "" if a["kind"] == "new" else f"{H.escape(str(a['old_value'] or ''))} → {H.escape(str(a['new_value'] or ''))}"
        rows.append(f"""<tr><td style="padding:6px;border-bottom:1px solid #ddd"><b>{label.get(a['kind'], a['kind'])}</b><br>{STATE_NAMES[a['state']]}</td>
<td style="padding:6px;border-bottom:1px solid #ddd"><a href="{H.escape(p.get('detail_url') or SITE)}">{H.escape(p.get('street') or '')}</a>, {H.escape(p.get('muni') or p.get('city') or '')}<br>
<span style="color:#555">{H.escape(p.get('class_label') or p.get('category_reason') or '')} · {H.escape(p.get('county') or '')}</span></td>
<td style="padding:6px;border-bottom:1px solid #ddd">Sale {H.escape(p.get('sale_date') or '—')}<br>Debt {money(p.get('judgment'))} · Value {money(p.get('net_value'))}</td>
<td style="padding:6px;border-bottom:1px solid #ddd">{H.escape((p.get('plaintiff') or '')[:60])}<br>{change}</td></tr>""")
    if not rows:
        return ""
    return f"""<div style="font-family:Arial,sans-serif;font-size:13px"><h2 style="margin:0 0 8px">CT / PA / NY / MA / DE / MD distressed commercial: {len(rows)} update{'s' if len(rows) != 1 else ''}</h2>
<p><a href="{SITE}?state=ct">Open the map</a> (use the state switcher at the top).</p>
<table style="border-collapse:collapse;width:100%">{''.join(rows)}</table></div>"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--states", nargs="*", default=["CT", "PA", "NY", "MA", "DE", "MD"])
    ap.add_argument("--db", default=str(ROOT / "data" / "region.db"))
    ap.add_argument("--no-email", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db = store.RegionDB(args.db)
    http = Http(delay=0.3)
    ts = store.now_iso()
    srcs = sources()
    for st in [s.upper() for s in args.states]:
        for name, fn in srcs.get(st, []):
            try:
                r = fn()
            except Exception as e:  # noqa: BLE001
                log.exception("%s %s failed", st, name)
                db.log_run(st, name, ts, 0, 0, {"fatal": str(e)[:300]})
                continue
            log.info("%s %s: %d placed by address", st, name, fill_locations(r["properties"], st, http))
            if st == "PA":
                from tracker.region.pa_snap import snap_all
                log.info("%s %s: %d put on their parcel", st, name, snap_all(http, r["properties"]))
            failed = {k.split(" (")[0].split(" sheriff")[0].split(" Complaint")[0].split(" Confession")[0].strip() for k in (r["errors"] or {})}
            failed |= {k.split()[0] for k in (r["errors"] or {})}
            stats = db.merge(st, name, r["properties"], ts, complete=not r["errors"] or len(r["errors"]) < 3, skip_counties=failed)
            db.log_run(st, name, ts, r["seen"], len(r["properties"]), r["errors"])
            log.info("%s %s: seen %d, tracked %d, %s, errors %s", st, name, r["seen"], len(r["properties"]), stats, r["errors"])
        out = ROOT / "data" / f"map_{st.lower()}.json"
        log.info("%s export: %s", st, db.export(st, out))
    pending = db.pending_alerts()
    html = email_html(pending)
    (ROOT / "data" / "last_region_email.html").write_text(html or "<p>No updates.</p>")
    if html and not args.no_email and os.environ.get("SMTP_HOST"):
        from tracker import notify
        try:
            n = sum(1 for a in pending if a["kind"] == "new")
            if notify.send(html, f"Distress tracker (CT/PA/NY/MA/DE/MD): {n} new, {len(pending) - n} updates"):
                db.mark_notified([a["id"] for a in pending])
        except Exception as e:  # noqa: BLE001
            log.error("Email failed: %s", e)
    else:
        db.mark_notified([a["id"] for a in pending])
    return 0


if __name__ == "__main__":
    sys.exit(main())

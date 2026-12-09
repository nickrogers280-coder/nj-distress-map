"""Tax sale certificates for two weeks in each county, one read; and a CourtListener check (run in Actions)."""
import logging, sys
from datetime import date, timedelta
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import bankruptcy, clerks, taxliens
from tracker.press import ocr_png

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
end = date.today(); start = end - timedelta(days=60)
try:
    import requests
    r = requests.get(bankruptcy.API, params={"type": "r", "court": "njb", "q": 'caseName:("SUNSHINE")', "filed_after": "2023-01-01"},
                     headers={"User-Agent": "NJ-Distress-Tracker/1.0"}, timeout=60)
    print("COURTLISTENER", r.status_code, r.text[:600].replace("\n", " "))
except Exception as e:
    print("COURTLISTENER ERROR", repr(e)[:300])
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    for ad in clerks.build_adapters({"lis_pendens_counties": [17, 3, 8, 1100, 20, 10, 2]}, b):
        try:
            gs = ad.doc_groups(taxliens.TSC_RE, start, end)
            rs = ad.doc_groups(taxliens.REDEEM_RE, start, end)
            print(ad.county, "TSC", len(gs), "REDEEM", len(rs))
            for g in gs[:2]:
                print(ad.county, "G", {k: g.get(k) for k in ("instrument", "doc_type", "recorded", "defendants", "plaintiffs", "town", "block", "lot", "street")})
            if gs:
                pngs = ad.pages(gs[0], 1)
                t = ocr_png(pngs[0]) if pngs else ""
                print(ad.county, "READ", len(pngs), taxliens.read_certificate(t), t[:400].replace("\n", " "))
        except Exception as e:  # noqa: BLE001
            print(ad.county, "ERROR", repr(e)[:300])
        ad.close()
    b.close()

"""Check Cumberland page fetch by document id, for a tax sale certificate and a lis pendens."""
import re, sys, time
from datetime import date
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import clerks
from tracker.lispendens import ocr_png
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ad = clerks.build_adapters({"lis_pendens_counties": [6]}, b, include_press=False)[0]
    tsc = ad.doc_groups(re.compile(r"TAX SALE CERT", re.I), date(2026, 10, 1), date(2026, 10, 15))
    print("TSC", len(tsc))
    for g in tsc[:2] + tsc[-2:]:
        t = time.time(); p = ad.pages(dict(g), 3)
        print("DOC", g["instrument"], g["recorded"], len(p), round(time.time() - t), "s", ad.last_error, repr(re.sub(r"\s+", " ", ocr_png(p[0]))[:200]) if p else "")
    g = dict(tsc[-1]); g.pop("inst_id", None)
    t = time.time(); p = ad.pages(g, 3); print("NO-ID", len(p), round(time.time() - t), "s", ad.last_error)
    ad.close(); b.close()

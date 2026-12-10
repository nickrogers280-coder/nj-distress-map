"""Check Cumberland certificate and lis pendens reading (open-then-fetch)."""
import re, sys, time
from datetime import date
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import clerks
from tracker.lispendens import ocr_png
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ad = clerks.build_adapters({"lis_pendens_counties": [6]}, b, include_press=False)[0]
    tsc = ad._group(ad._search(re.compile(r"^TAX SALE CERTIFICATE$", re.I), date(2026, 10, 15), date(2026, 10, 15)))
    print("TSC", len(tsc))
    for g in tsc[:3]:
        t = time.time(); p = ad.pages(dict(g), 2)
        print("DOC", g["instrument"], len(p), round(time.time() - t), "s", ad.last_error, repr(re.sub(r"\s+", " ", ocr_png(p[0]))[:160]) if p else "")
    ad.close(); b.close()

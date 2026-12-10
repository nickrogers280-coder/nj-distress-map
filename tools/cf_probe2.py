"""Debug Cumberland tax sale certificate lookup."""
import re, sys, time
from datetime import date
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import clerks
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ad = clerks.build_adapters({"lis_pendens_counties": [6]}, b, include_press=False)[0]
    ad._search_page()
    print("TREE TAX", [(c, n) for c, n in ad._types if re.search(r"TAX|CERT|REDEM", n, re.I)])
    rows = ad._search(re.compile(r"TAX SALE CERT", re.I), date(2026, 10, 15), date(2026, 10, 15))
    print("ROWS", len(rows), rows[:2])
    print("PAGE", ad._page_of())
    sub = [ (f.name, f.evaluate("() => [...document.querySelectorAll('[onclick*=navigateResults]')].map(a => a.getAttribute('onclick'))")) for f in ad.page.frames if f.name in ('subnav','resnavframe','resultFrame') ]
    print("NAV", sub)
    if rows:
        g = ad._group(rows)[-1]
        print("G", g["instrument"], g["doc_type"])
        t = time.time(); p = ad.pages(dict(g), 2); print("PAGES", len(p), round(time.time() - t), ad.last_error)
    ad.close(); b.close()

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
    rl = ad.page.frame(name="resultListFrame")
    print("LINKS", rl and rl.evaluate("() => [...document.querySelectorAll(\"a[id^='inst']\")].map(a => JSON.stringify(a.innerText)).slice(0,5)"))
    if rows:
        g = ad._group(rows)[-1]
        print("G", g["instrument"], g["doc_type"])
        g.pop("inst_id", None)
        import logging; logging.basicConfig(level=logging.INFO)
        try:
            p = ad._pages(dict(g), 2); print("PAGES", len(p))
        except Exception as e:
            import traceback; traceback.print_exc()
            rl = ad.page.frame(name="resultListFrame")
            print("AFTER LINKS", rl and rl.evaluate("() => [...document.querySelectorAll(\"a[id^='inst']\")].map(a => JSON.stringify(a.innerText)).slice(0,20)"))
            v = next((f for f in ad.page.frames if f.name == "docImgViewFrame"), None)
            print("VIEWER", v and v.url[:150], v and v.evaluate("() => [typeof getNumPages === 'function' ? getNumPages() : 'nofn', document.body.innerText.slice(0, 300)]"))
            di = next((f for f in ad.page.frames if f.name == "documentFrame"), None)
            print("DOCINFO", di and di.evaluate("() => document.body.innerText.slice(0, 800)"))
            for wait in (0, 10, 20):
                ad.page.wait_for_timeout(wait * 1000)
                for i in (1, 2):
                    sel = ad.ctx.request.get(f"{ad.ROOT}imageViewer/getPage.do?addWatermarks=false&isPreview=false&instnum={g.get('inst_id') or rows[-1]['inst_id']}&pageNumber={i}")
                    r = ad.ctx.request.get(f"{ad.ROOT}viewImagePNG.do?ver={int(time.time()*1000)}&instnum={rows[-1]['inst_id']}&isPreview=false")
                    print("TRY", wait, i, sel.status, sel.text()[:120].replace("\n", " "), r.status, r.headers.get("content-type"), len(r.body()))
            print("FRAMES", [(f.name, f.url[:90]) for f in ad.page.frames if 'blank' not in f.url])
    ad.close(); b.close()

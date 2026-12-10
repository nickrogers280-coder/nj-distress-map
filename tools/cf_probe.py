"""Live check of the Cumberland (CountyFusion) adapter."""
import re, sys, time
from datetime import date
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import clerks
from tracker.lispendens import LP_FORECLOSURE, LP_IN_REM, LP_PLAIN, ocr_png, parse_lis_pendens
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ads = clerks.build_adapters({"lis_pendens_counties": [6]}, b, include_press=False)
    ad = ads[0]
    import logging; logging.basicConfig(level=logging.INFO)
    t = time.time()
    print("TYPES", [n for n in ad.doc_types() if re.search(r"LIS|TAX|CERT|REDEM|LIEN", n)])
    print("CODES", [c for c, n in ad._types if re.search(r"^LIS PENDENS", n)])
    gs = ad.lp_groups(date(2026, 11, 1), date(2026, 11, 30), LP_FORECLOSURE, LP_PLAIN, LP_IN_REM)
    import os; os.makedirs("probe_out", exist_ok=True); ad.page.screenshot(path="probe_out/cf_after.png", full_page=True)
    for f in ad.page.frames:
        try: print("FR", f.name, f.url[:100], f.evaluate("() => document.body.innerText.slice(0,200)").replace("\n", " | "))
        except Exception: pass
    print("LP GROUPS", len(gs), round(time.time() - t), "s", gs[:2])
    for g in gs[:2]:
        t = time.time()
        pngs = ad.pages(g, 4)
        texts = [ocr_png(x) for x in pngs]
        import os; os.makedirs("probe_out", exist_ok=True)
        for i, x in enumerate(pngs[:2]):
            open(f"probe_out/cf_{g['instrument']}_{i}.png", "wb").write(x)
        print("  sizes", [len(x) for x in pngs], "ocr", repr("\n".join(texts)[:300]))
        print("  parsed", {k: info.get(k) for k in ("block", "lot", "street", "city", "muni_name", "docket")})
        info = parse_lis_pendens("\n".join(texts))
        print("DOC", g["instrument"], g["doc_type"], "pages", len(pngs), round(time.time() - t), "s err", ad.last_error, "town", g["town"])
        print("  parties", g["defendants"][:3], "|", g["plaintiffs"][:2])
        print("  parsed", {k: info.get(k) for k in ("block", "lot", "street", "city", "muni_name", "docket")})
    ad.close(); b.close(); raise SystemExit
    tsc = ad.doc_groups(re.compile(r"TAX SALE", re.I), date(2026, 10, 1), date(2026, 10, 31))
    print("TSC GROUPS", len(tsc), tsc[:2])
    dis = ad.discharge_groups(date(2026, 11, 1), date(2026, 11, 30), None)
    print("DISCHARGES", len(dis), dis[:1])
    ad.close(); b.close()

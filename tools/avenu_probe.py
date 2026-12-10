"""Live check of the Gloucester (Avenu i2e) adapter: index, parties, page images, OCR."""
import re, sys, time
from datetime import date
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import clerks
from tracker.lispendens import LP_FORECLOSURE, LP_IN_REM, LP_PLAIN, ocr_png, parse_lis_pendens
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ad = clerks.AvenuAdapter(19, "Gloucester", clerks.AVENU_SITES[19][1], b)
    ad._start()
    ids = ad._ids(re.compile(r"LIS PENDENS", re.I), re.compile(r"DISCH", re.I))
    print("IDS", ids, len(ad._types))
    ad._run_search(ids, date(2026, 11, 1), date(2026, 11, 30))
    body = ad.page.inner_text("body")
    i = body.find("rows)"); print("HEADER", body[max(0, i - 300):i + 5].replace("\n", " "))
    print("SELVAL", ad.page.eval_on_selector("select[name$='DocumentType']", "s => [...s.selectedOptions].map(o=>o.value)"))
    print("GRID", ad._grid_rows()[:3])
    import os; os.makedirs("probe_out", exist_ok=True); ad.page.screenshot(path="probe_out/av_search.png", full_page=True)
    t = time.time()
    gs = ad.lp_groups(date(2026, 11, 1), date(2026, 11, 30), LP_FORECLOSURE, LP_PLAIN, LP_IN_REM)
    print("LP GROUPS", len(gs), round(time.time() - t), "s", gs[:2])
    for g in gs[:4]:
        t = time.time()
        pngs = ad.pages(g, 4)
        texts = [ocr_png(x) for x in pngs]
        info = parse_lis_pendens("\n".join(texts))
        print("DOC", g["instrument"], "pages", len(pngs), [len(x) for x in pngs], round(time.time() - t), "s", "err", ad.last_error)
        print("  parties", g["defendants"][:4], "|", g["plaintiffs"][:3])
        print("  parsed", {k: info.get(k) for k in ("block", "lot", "street", "city", "muni_name", "mortgage_amount", "docket", "attorney")})
        j = "\n".join(texts); k = j.find("Block")
        print("  BLOCKTEXT", repr(j[max(0, k - 200):k + 300]))
    ad.close(); b.close(); raise SystemExit
    tsc = ad.doc_groups(re.compile(r"TAX SALE CERT", re.I), date(2026, 10, 1), date(2026, 10, 31))
    print("TSC GROUPS", len(tsc), tsc[:2])
    dis = ad.discharge_groups(date(2026, 11, 1), date(2026, 11, 7), None)
    print("DISCHARGES", len(dis), dis[:2])
    ad.close(); b.close()

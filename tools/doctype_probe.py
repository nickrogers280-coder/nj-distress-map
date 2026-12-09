"""List each connected clerk's document types that look like tax sale certificates, redemptions
or bankruptcy notices, and count recent ones (run in Actions)."""
import re, sys
from datetime import date, timedelta
sys.path.insert(0, ".")
from playwright.sync_api import sync_playwright
from tracker import clerks

RX = re.compile(r"TAX|CERT|REDEM|BANKR|T\.?S\.?C|LIEN", re.I)
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ads = clerks.build_adapters({"lis_pendens_counties": [2, 17, 3, 8, 1100, 20, 15, 10]}, b)
    for ad in ads:
        try:
            if isinstance(ad, clerks.PressAdapter):
                names = ad.client.doc_types()
            elif isinstance(ad, clerks.NewVisionAdapter):
                names = [d["name"] + " =" + d["value"] for d in ad.doc_types()]
            elif isinstance(ad, clerks.AcclaimAdapter):
                ad._start(); names = [f"{n} ={i}" for i, n in ad._types]
                names += re.findall(r"[^<>\"|]{0,40}TAX SALE[^<>\"]{0,80}", ad._page)[:10]
            else:
                ad.page.goto(ad.base + "DocIndex?s=date", wait_until="domcontentloaded", timeout=60000)
                names = ad.page.eval_on_selector("select[name=dt]", "s => [...s.options].map(o => o.text.trim() + ' =' + o.value)")
            print(ad.county, "TYPES", [n for n in names if RX.search(n)])
        except Exception as e:  # noqa: BLE001
            print(ad.county, "ERROR", repr(e)[:300])
        ad.close()
    b.close()

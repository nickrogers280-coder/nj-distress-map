"""Probe Massachusetts foreclosure sources: Mass Public Notices search, MassCourts, registries, auctioneers."""
import json, os, re
from playwright.sync_api import sync_playwright

os.makedirs("probe_out", exist_ok=True)
PAGES = {
    "mpn_home": "https://www.masspublicnotices.org/",
    "masscourts": "https://www.masscourts.org/eservices/home.page",
    "masslandrecords": "https://www.masslandrecords.com/",
    "towne": "https://towneauction.com/",
    "harmon_auctions": "https://www.harmonlawoffices.com/auctions",
    "commonwealth": "https://www.commonwealthauction.com/",
    "mcinnis": "https://www.paulmcinnis.com/",
    "dean": "https://www.deanassociatesinc.com/",
    "sullivan": "https://www.sullivan-sullivan.com/",
    "jjmanning": "https://jjmanning.com/",
}
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
    for name, url in PAGES.items():
        p = ctx.new_page()
        try:
            r = p.goto(url, wait_until="domcontentloaded", timeout=60000)
            p.wait_for_timeout(5000)
            links = p.evaluate("() => [...document.querySelectorAll('a[href]')].map(a => [(a.innerText||'').trim().slice(0,80), a.href])")
            open(f"probe_out/{name}.txt", "w").write(p.inner_text("body"))
            json.dump({"status": r and r.status, "url": p.url, "title": p.title(), "links": links,
                       "captcha": "captcha" in p.content().lower()}, open(f"probe_out/{name}.json", "w"), indent=1)
            print(name, r and r.status, p.url)
        except Exception as e:
            print(name, "FAILED", e)
        p.close()
    # Mass Public Notices: run a search and open the first notice.
    p = ctx.new_page()
    log = []
    try:
        p.goto(PAGES["mpn_home"], wait_until="networkidle", timeout=60000)
        open("probe_out/mpn_inputs.json", "w").write(json.dumps(p.evaluate("() => [...document.querySelectorAll('input,select')].map(x => [x.tagName, x.id, x.name, x.type, x.offsetParent !== null])")))
        box = p.locator("input[id$='txtSearch']").first
        box.fill("mortgagee's sale")
        p.locator("input[id$='btnGo']").first.click()
        p.wait_for_timeout(8000)
        open("probe_out/mpn_results.txt", "w").write(p.inner_text("body"))
        open("probe_out/mpn_results.html", "w").write(p.content())
        v = p.locator("input[value='View'], a:has-text('View')").first
        if v.count():
            v.click()
            p.wait_for_timeout(8000)
            open("probe_out/mpn_detail.txt", "w").write(p.inner_text("body"))
            open("probe_out/mpn_detail.html", "w").write(p.content())
            print("detail captcha:", "recaptcha" in p.content().lower())
    except Exception as e:
        print("mpn search FAILED", e)
    b.close()

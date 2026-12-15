import os, json
from playwright.sync_api import sync_playwright
os.makedirs("probe_out", exist_ok=True)
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(user_agent=UA)
    p = ctx.new_page()
    r = p.goto("https://www.harmonlawoffices.com/view-all-auctions", wait_until="networkidle", timeout=90000)
    p.wait_for_timeout(4000)
    open("probe_out/h1.html", "w").write(p.content())
    print("harmon", r and r.status, p.evaluate("() => document.querySelectorAll('table tbody tr').length"),
          p.evaluate("() => [...document.querySelectorAll('select')].map(s => s.name)"))
    p2 = ctx.new_page()
    r = p2.goto("https://www.masspublicnotices.org/", wait_until="networkidle", timeout=90000)
    print("mpn", r and r.status, p2.url)
    p2.locator("input[id$='txtSearch']").first.fill("mortgagee's sale")
    p2.locator("input[id$='btnGo']").first.click()
    p2.wait_for_load_state("networkidle", timeout=90000)
    p2.wait_for_timeout(3000)
    h = p2.content()
    open("probe_out/m1.html", "w").write(h)
    print("mpn results", h.count("hdnPKValue"), "pages" , "Page 1 of" in h)
    sel = p2.locator("select[name$='ddlPerPage']").first
    print("perpage sel", sel.count())
    if sel.count():
        sel.select_option("50"); p2.wait_for_load_state("networkidle", timeout=90000); p2.wait_for_timeout(3000)
        h = p2.content(); open("probe_out/m2.html", "w").write(h); print("after perpage", h.count("hdnPKValue"))
    nxt = p2.locator("a:has-text('Next'), input[value='Next'], a[id*='Next']")
    print("next count", nxt.count(), [nxt.nth(i).evaluate("e => e.outerHTML.slice(0,200)") for i in range(min(3, nxt.count()))])
    b.close()

"""Save rendered HTML + text + links of a set of pages to probe_out/ (uploaded as an Actions artifact)."""
import json, os, re, sys
from playwright.sync_api import sync_playwright

PAGES = {
    "mercer": "https://mercercounty.org/government/sheriff-/informational/sheriff-s-foreclosure-sale",
    "ocean": "https://sheriff.co.ocean.nj.us/frmForeclosures",
    "somerset": "https://www.somersetcountynj.gov/government/elected-officials/sheriff-s-office/divisions/sheriff-sales",
    "sussex": "https://www.sussexcountysheriff.com/foreclosure-listings",
    "warren": "https://www.wcsheriffnj.gov/oldforeclosures",
    "warren_home": "https://www.wcsheriffnj.gov/",
    "gloucester_clerk": "https://i2e.uslandrecords.com/NJ/Gloucester/D/Default.aspx",
    "camden_clerk": "https://www.camdencounty.com/service/county-clerk/online-property-records/",
    "capemay_clerk": "https://capemaycountynj.gov/1263/Land-Records-Public-Search",
}
os.makedirs("probe_out", exist_ok=True)
only = [a for a in sys.argv[1:] if a in PAGES or a.startswith("http")] or list(PAGES)
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
    for name in only:
        url = PAGES.get(name, name)
        p = ctx.new_page()
        try:
            r = p.goto(url, wait_until="domcontentloaded", timeout=90000)
            p.wait_for_timeout(6000)
            html = p.content()
            links = p.evaluate("() => [...document.querySelectorAll('a[href],iframe[src]')].map(a => [(a.innerText||'').trim().slice(0,80), a.href || a.src])")
            frames = [(f.url, f.content()) for f in p.frames[1:] if f.url.startswith("http")]
            open(f"probe_out/{name}.html", "w").write(html)
            open(f"probe_out/{name}.txt", "w").write(p.inner_text("body"))
            json.dump({"status": r and r.status, "url": p.url, "title": p.title(), "links": links,
                       "frames": [u for u, _ in frames]}, open(f"probe_out/{name}.json", "w"), indent=1)
            for i, (u, h) in enumerate(frames):
                open(f"probe_out/{name}_frame{i}.html", "w").write(h)
            print(name, r and r.status, p.url, len(html))
        except Exception as e:
            print(name, "FAILED", e)
        p.close()
    b.close()

"""Record the API calls behind Column's public-notice search (newyork.column.us, also PA/CT sites)."""
import json, os, sys
from playwright.sync_api import sync_playwright

os.makedirs("probe_out", exist_ok=True)
sites = sys.argv[1:] or ["https://newyork.column.us/search", "https://www.publicnoticepa.com/", "https://www.ctpublicnotice.com/"]
log = []
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
    for site in sites:
        p = ctx.new_page()
        def on_resp(r, site=site):
            u = r.url
            if any(u.endswith(x) for x in (".js", ".css", ".png", ".svg", ".woff2", ".woff", ".ico", ".jpg")):
                return
            try:
                body = r.text()[:4000] if r.request.resource_type in ("xhr", "fetch") else ""
            except Exception:
                body = ""
            log.append({"site": site, "url": u, "method": r.request.method, "type": r.request.resource_type,
                        "status": r.status, "post": (r.request.post_data or "")[:3000], "body": body})
        p.on("response", on_resp)
        try:
            p.goto(site, wait_until="networkidle", timeout=90000)
            p.wait_for_timeout(4000)
            for sel in ["input[type=search]", "input[placeholder*='earch']", "input[type=text]"]:
                if p.locator(sel).count():
                    p.locator(sel).first.fill("notice of sale referee")
                    p.keyboard.press("Enter")
                    break
            p.wait_for_timeout(8000)
            open(f"probe_out/col_{len(log)}.txt", "w").write(p.inner_text("body"))
            open(f"probe_out/col_{len(log)}.html", "w").write(p.content())
        except Exception as e:
            print(site, "FAILED", e)
        p.close()
    b.close()
json.dump(log, open("probe_out/column_calls.json", "w"), indent=1)
print(len(log), "calls")

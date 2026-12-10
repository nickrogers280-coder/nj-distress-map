"""Do one owner-name search on each clerk site through its own page and record what it sends and gets back."""
import json, os, re, sys
from playwright.sync_api import sync_playwright
os.makedirs("probe_out", exist_ok=True)
NAME = sys.argv[1] if len(sys.argv) > 1 else "PROVIDENT"
which = sys.argv[2:] or ["mercer", "hudson", "union", "gloucester", "cumberland"]

def cap(page, store):
    def on_req(r):
        if r.resource_type in ("xhr", "fetch", "document") and r.method == "POST":
            store.append({"url": r.url, "body": (r.post_data or "")[:1500]})
    page.on("request", on_req)

def dump(page, name):
    open(f"probe_out/n_{name}.html", "w").write(page.content())
    try: open(f"probe_out/n_{name}.txt", "w").write(page.inner_text("body"))
    except Exception: pass
    page.screenshot(path=f"probe_out/n_{name}.png", full_page=True)

with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1400, "height": 1000},
                        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
    for site in which:
        p = ctx.new_page(); reqs = []; cap(p, reqs)
        p.on("dialog", lambda d: d.accept())
        try:
            if site == "mercer":
                p.goto("https://records.mercercounty.org/publicsearch/", wait_until="networkidle", timeout=90000)
                print("MERCER INPUTS", p.evaluate("() => [...document.querySelectorAll('input,select,button')].map(e => (e.tagName + ':' + (e.name||e.id||'') + ':' + (e.placeholder||e.innerText||'')).slice(0,80))"))
                inp = p.query_selector("input[placeholder*='ame' i], input[name*='ame' i], input[id*='ame' i], input[type=text]")
                inp.fill(NAME); p.keyboard.press("Enter"); p.wait_for_timeout(6000)
            elif site == "hudson":
                p.goto("https://acclaim.hcnj.us/AcclaimWeb/", wait_until="networkidle", timeout=90000)
                p.goto("https://acclaim.hcnj.us/AcclaimWeb/search/SearchTypeName", wait_until="networkidle", timeout=90000)
                btn = p.query_selector("#btnButton, input[value*='Accept' i], button:has-text('Accept')")
                if btn: btn.click(); p.wait_for_load_state("networkidle"); p.wait_for_timeout(2000)
                if "SearchTypeName" not in p.url:
                    p.goto("https://acclaim.hcnj.us/AcclaimWeb/search/SearchTypeName", wait_until="networkidle", timeout=90000)
                print("HUDSON INPUTS", p.evaluate("() => [...document.querySelectorAll('input,select,button')].filter(e=>e.type!=='hidden').map(e => (e.tagName + ':' + (e.name||e.id||'') + ':' + (e.value||e.innerText||'')).slice(0,60))"))
                p.fill("input[name='SearchOnName'], #SearchOnName", NAME)
                p.click("#btnSearch, input[value='Search'], button:has-text('Search')"); p.wait_for_timeout(8000)
            elif site == "union":
                p.goto("https://clerk.ucnj.org/UCPA/DocIndex?s=name", wait_until="domcontentloaded", timeout=90000)
                print("UNION INPUTS", p.evaluate("() => [...document.querySelectorAll('input,select')].map(e => (e.tagName + ':' + (e.name||'') + ':' + (e.type||'') + ':' + (e.value||'')).slice(0,60))"))
                txt = p.query_selector("input[name=n], input[name=name], input[type=text]")
                txt.fill(NAME)
                with p.expect_navigation(timeout=90000):
                    p.click("input[type=submit]")
                p.wait_for_timeout(2000)
            elif site == "gloucester":
                p.goto("https://i2e.uslandrecords.com/NJ/Gloucester/D/Default.aspx", wait_until="networkidle", timeout=90000)
                print("GLOU INPUTS", p.evaluate("() => [...document.querySelectorAll('input,select')].filter(e=>e.type!=='hidden' && e.name && e.name.startsWith('SearchFormEx1')).map(e => e.name + '=' + (e.value||''))"))
                p.fill("input[name$='ACSTextBox_LastName1']", NAME)
                p.click("input[name$='btnSearch']"); p.wait_for_load_state("networkidle"); p.wait_for_timeout(4000)
            elif site == "cumberland":
                u, pw_ = os.environ.get("CUMBERLAND_USER"), os.environ.get("CUMBERLAND_PASSWORD")
                sys.path.insert(0, ".")
                from tracker import clerks
                ad = clerks.CountyFusionAdapter(6, "Cumberland", "CumberlandNJ", b, u, pw_)
                ad._search_page()
                crit = ad._frame("() => typeof executeSearch === 'function' && !!document.getElementById('FROMDATE')")
                print("CF INPUTS", crit.evaluate("() => [...document.querySelectorAll('input,select')].filter(e=>e.type!=='hidden').map(e => (e.name||e.id) + ':' + e.type).slice(0,40)"))
                p.close(); p = ad.page
            dump(p, site)
            print("REQS", site, json.dumps([r for r in reqs if not re.search(r"\.(js|css|png)", r["url"])][:8])[:3000])
            body = p.inner_text("body")
            print("TEXT", site, re.sub(r"\s+", " ", body)[:1200])
        except Exception as e:
            print("ERR", site, repr(e)[:400])
            try: dump(p, site)
            except Exception: pass
    b.close()

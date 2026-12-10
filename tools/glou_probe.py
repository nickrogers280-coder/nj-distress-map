"""Explore Gloucester's Avenu i2e site: Recorded Date Search for one doc type, dump results + one document."""
import os, sys, json
from playwright.sync_api import sync_playwright
BASE = "https://i2e.uslandrecords.com/NJ/Gloucester/D/Default.aspx"
os.makedirs("probe_out", exist_ok=True)
def dump(p, name):
    open(f"probe_out/{name}.html", "w").write(p.content())
    try:
        open(f"probe_out/{name}.txt", "w").write(p.inner_text("body"))
    except Exception:
        pass
    p.screenshot(path=f"probe_out/{name}.png", full_page=True)
    print("DUMP", name, p.url)
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(user_agent="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36", viewport={"width": 1400, "height": 1000})
    p = ctx.new_page()
    p.on("dialog", lambda d: d.dismiss())
    p.goto(BASE, wait_until="networkidle", timeout=90000)
    p.select_option("select[name='SearchCriteriaName1$DDL_SearchName']", "Recorded Land Recorded Date Search")
    p.wait_for_load_state("networkidle"); p.wait_for_timeout(2000)
    dump(p, "g_form")
    print("FIELDS", p.evaluate("() => [...document.querySelectorAll('input,select')].filter(e=>e.name && !e.name.startsWith('__') && e.type!='hidden').map(e=>e.name+'='+(e.value||''))"))
    p.evaluate("""() => { const s = document.querySelector("select[name$='DocumentType']");
        for (const o of s.options) o.selected = (o.value === '80'); s.dispatchEvent(new Event('change', {bubbles: true})); }""")
    p.evaluate("""() => { for (const [k, v] of [['DateFrom', '11/01/2026'], ['DateTo', '11/30/2026']]) {
        const el = document.querySelector(`input[name$='ACSTextBox_${k}']`); if (el) el.value = v; } }""")
    p.click("input[name$='btnSearch']")
    p.wait_for_load_state("networkidle"); p.wait_for_timeout(4000)
    dump(p, "g_results")
    links = p.evaluate("() => [...document.querySelectorAll('a')].map(a => (a.innerText||'').trim().slice(0,40) + ' | ' + (a.getAttribute('href')||'').slice(0,120)).filter(s => s.includes('DocList') || s.includes('doPostBack'))")
    print("LINKS", json.dumps(links[:40]))
    first = p.query_selector("a[href*='DocList1$GridView_Document']") or p.query_selector("#DocList1_GridView_Document a")
    if first:
        first.click(); p.wait_for_load_state("networkidle"); p.wait_for_timeout(5000)
        dump(p, "g_doc")
        imgs = p.evaluate("() => [...document.querySelectorAll('img,iframe')].map(e => e.src).filter(s=>s && !s.includes('.gif'))")
        print("IMGS", imgs[:20])
    for name, url in (("cm_index", "https://press.capemaycountynj.gov/PRODPRESS/index.aspx"),
                      ("cm_clerk", "https://press.capemaycountynj.gov/PRODPRESS/clerk/ClerkHome.aspx?op=basic")):
        q = ctx.new_page()
        try:
            r = q.goto(url, wait_until="domcontentloaded", timeout=60000); q.wait_for_timeout(3000)
            print("CM", name, r and r.status, q.url, q.title())
            print("CMLINKS", q.evaluate("() => [...document.querySelectorAll('a[href],iframe,frame')].map(a => (a.innerText||'').trim().slice(0,40)+' | '+(a.href||a.src)).slice(0,40)"))
            print("CMFIELDS", q.evaluate("() => [...document.querySelectorAll('input,select')].map(e=>e.name).filter(Boolean).slice(0,40)"))
            dump(q, name)
        except Exception as e:
            print("CM", name, "ERR", e)
    b.close()

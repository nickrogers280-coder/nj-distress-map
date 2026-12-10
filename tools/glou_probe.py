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
    reqs = []
    p.on("response", lambda r: reqs.append(f"{r.status} {r.headers.get('content-type','')} {r.url[:200]}"))
    p.click("a[id='DocList1_GridView_Document_ctl02_ButtonRow_Doc. #_0']")
    p.wait_for_load_state("networkidle"); p.wait_for_timeout(4000)
    dump(p, "g_doc")
    print("DETAIL", p.inner_text("body")[p.inner_text("body").find("Doc. #"):][:100])
    reqs.clear()
    p.click("#DocList1_GridView_Document_ctl02_ImgBut")
    p.wait_for_load_state("networkidle"); p.wait_for_timeout(8000)
    dump(p, "g_img")
    for pg in ctx.pages[1:]:
        try:
            pg.wait_for_load_state("networkidle"); print("POPUP", pg.url); dump(pg, "g_popup")
        except Exception as e:
            print("POPUP ERR", e)
    print("REQS", json.dumps([r for r in reqs if "image" in r or "pdf" in r or "Image" in r or "aspx" in r][:40]))
    for name, url in (("cm_lr", "https://clerk.capemaycountynj.gov/landrecords/"),):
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

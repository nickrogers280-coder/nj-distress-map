"""Log in to Cumberland's Kofile CountyFusion with the CUMBERLAND_* secrets and dump the pages/frames seen.
Never prints the credentials."""
import os, sys
from playwright.sync_api import sync_playwright
URL = "https://countyfusion1.kofiletech.us/countyweb/loginDisplay.action?countyname=CumberlandNJ"
user, pw_ = os.environ.get("CUMBERLAND_USER"), os.environ.get("CUMBERLAND_PASSWORD")
print("secrets present:", bool(user), bool(pw_))
os.makedirs("probe_out", exist_ok=True)
def dump(p, name):
    open(f"probe_out/{name}.html", "w").write(p.content())
    p.screenshot(path=f"probe_out/{name}.png", full_page=True)
    for i, f in enumerate(p.frames[1:]):
        try:
            open(f"probe_out/{name}_f{i}.html", "w").write(f"<!-- {f.name} {f.url} -->\n" + f.content())
        except Exception as e:
            print("frame err", e)
    print("DUMP", name, p.url, [ (f.name, f.url[:120]) for f in p.frames])
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    ctx = b.new_context(viewport={"width": 1400, "height": 1000})
    p = ctx.new_page()
    p.on("dialog", lambda d: (print("DIALOG", d.message[:200]), d.accept()))
    p.goto(URL, wait_until="networkidle", timeout=90000)
    dump(p, "c_login")
    print("FIELDS", p.evaluate("() => [...document.querySelectorAll('input,select,button')].map(e => e.tagName + ':' + (e.name||e.id) + ':' + e.type)"))
    if user and pw_:
        p.fill("input[name='userId'], input#userId, input[type='text']", user)
        p.fill("input[type='password']", pw_)
        btn = p.query_selector("input[type='submit'], button[type='submit'], input[value*='Login' i], a:has-text('Login')")
        if btn:
            btn.click()
        else:
            p.keyboard.press("Enter")
        p.wait_for_load_state("networkidle", timeout=90000); p.wait_for_timeout(5000)
        dump(p, "c_after")
        for f in p.frames:
            try:
                links = f.evaluate("() => [...document.querySelectorAll('a,input[type=button],input[type=submit],img[onclick]')].map(a => (a.innerText||a.value||a.alt||'').trim().slice(0,50) + ' | ' + (a.getAttribute('href')||a.getAttribute('onclick')||'').slice(0,150)).filter(s => s.length > 4).slice(0,60)")
                print("FRAME", f.name, f.url[:120], links)
            except Exception as e:
                print("frame err", e)
    b.close()

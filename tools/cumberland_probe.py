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
        p.fill("input[name='username']", user)
        p.fill("input[name='password']", pw_)
        print("LOGIN BUTTONS", p.evaluate("() => [...document.querySelectorAll('button')].map(b => b.innerText.trim() + ' visible=' + (b.offsetParent !== null) + ' onclick=' + (b.getAttribute('onclick')||'').slice(0,80))"))
        vis = [b for b in p.query_selector_all("button") if b.is_visible() and "login" in (b.inner_text() or "").lower()]
        if vis:
            vis[0].click()
        else:
            p.press("input[name='password']", "Enter")
        p.wait_for_load_state("networkidle", timeout=90000); p.wait_for_timeout(5000)
        dump(p, "c_after")
        body = p.frame(name="bodyframe")
        if body and "disclaimer" in body.url:
            body.click("text=Accept")
            p.wait_for_load_state("networkidle"); p.wait_for_timeout(6000)
        dump(p, "c_home")
        for f in p.frames:
            try:
                links = f.evaluate("() => [...document.querySelectorAll('a,input[type=button],input[type=submit],img[onclick]')].map(a => (a.innerText||a.value||a.alt||'').trim().slice(0,50) + ' | ' + (a.getAttribute('href')||a.getAttribute('onclick')||'').slice(0,150)).filter(s => s.length > 4).slice(0,60)")
                print("FRAME", f.name, f.url[:120], links)
            except Exception as e:
                print("frame err", e)
        p.wait_for_timeout(6000)
        dyn = crit = None
        for f in p.frames:
            try:
                has = f.evaluate("() => [typeof check === 'function', !!document.getElementById('instTree'), typeof executeSearch === 'function', !!document.getElementById('FROMDATE')]")
                print("HAS", f.name, has)
                if has[1] and not dyn: dyn = f
                if has[2] and has[3] and not crit: crit = f
            except Exception as e:
                pass
        print("USING", dyn and dyn.name, crit and crit.name)
        try:
            print("TREE", dyn.evaluate("""() => { const t = $('#instTree'); t.tree('getChildren').forEach(n => t.tree('uncheck', n.target));
                const roots = t.tree('getRoots'); const out = [];
                const walk = (n, d) => { out.push('  '.repeat(d) + n.text.replace(/<[^>]+>/g,'')); (t.tree('getChildren', n.target) || []).forEach(c => {}); };
                roots.forEach(r => walk(r, 0));
                const lp = t.tree('find', null) ; return out; }"""))
            print("CHECK", dyn.evaluate("""() => { const t = $('#instTree'); let hit = null;
                const all = t.tree('getChildren'); for (const n of all) { if (n.text.replace(/<[^>]+>/g,'').trim() === 'Lis Pendens') hit = n; }
                if (hit) { t.tree('check', hit.target); t.tree('expand', hit.target); }
                return [hit ? 'checked' : 'missing', (t.tree('getChildren', hit && hit.target) || []).map(c => c.text.replace(/<[^>]+>/g,'') + '=' + c.id)]; }"""))
            print("DATES", crit.evaluate("""() => { $('#FROMDATE').datebox('setValue', '11/01/2026'); $('#TODATE').datebox('setValue', '11/30/2026');
                return [document.querySelector('input[name=FROMDATE]').value, document.querySelector('input[name=TODATE]').value]; }"""))
            crit.evaluate("() => executeSearch()")
            p.wait_for_timeout(12000)
            dump(p, "c_results")
            for f in p.frames:
                if f.name in ("resultFrame", "resultListFrame", "resnavframe", "documentFrame") or "result" in f.url.lower():
                    try:
                        print("RES", f.name, f.url[:120], f.inner_text("body")[:1500].replace("\n", " | "))
                    except Exception as e:
                        print("RES err", f.name, e)
            rl = [f for f in p.frames if f.name == "resultListFrame"][0]
            reqs = []
            p.on("response", lambda r: reqs.append(f"{r.status} {(r.headers.get('content-type') or '')[:30]} {r.url[:180]}"))
            rl.click("#inst2")
            p.wait_for_timeout(10000)
            dump(p, "c_doc")
            for f in p.frames:
                try:
                    t = f.inner_text("body")
                    if len(t.strip()) > 40 and f.name not in ("resultListFrame", "criteriaframe", "dynSearchFrame"):
                        print("DOCFRAME", f.name, f.url[:150], t[:1500].replace("\n", " | "))
                except Exception:
                    pass
            print("REQS", [r for r in reqs if "blank.jsp" not in r][:40])
            for f in p.frames:
                try:
                    links = f.evaluate("() => [...document.querySelectorAll('a,img[onclick],input[type=button]')].map(a => (a.innerText||a.title||a.alt||a.value||'').trim().slice(0,40) + ' | ' + (a.getAttribute('onclick')||a.getAttribute('href')||'').slice(0,140)).filter(s => /image|view|page|legal|block|lot/i.test(s)).slice(0,25)")
                    if links: print("DOCLINKS", f.name, links)
                except Exception:
                    pass
        except Exception as e:
            print("SEARCH ERR", repr(e)[:500])
        # one level deeper: nested frames inside the body frame
        for f in p.frames:
            for c in f.child_frames:
                print("CHILD", f.name, "->", c.name, c.url[:150])
    b.close()

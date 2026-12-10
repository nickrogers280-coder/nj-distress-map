"""Print what a clerk search page shows (title, form fields, first text) - run in Actions."""
import sys
from playwright.sync_api import sync_playwright
url = sys.argv[1]
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    p = b.new_page()
    r = p.goto(url, wait_until="domcontentloaded", timeout=90000)
    print("STATUS", r and r.status, "URL", p.url, "TITLE", p.title())
    print("FIELDS", p.evaluate("() => [...document.querySelectorAll('input,select')].map(e => e.name).filter(Boolean).slice(0,60)"))
    print("TEXT", p.inner_text("body")[:1500])
    print("LINKS", p.evaluate("() => [...document.querySelectorAll('a[href],iframe[src]')].map(a => a.href || a.src).slice(0,80)"))
    b.close()

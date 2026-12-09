import re, requests
for u in ["https://ecf.njb.uscourts.gov/cgi-bin/rss_outside.pl", "https://ecf.njb.uscourts.gov/cgi-bin/rss_outside.pl?Petition"]:
    try:
        r = requests.get(u, headers={"User-Agent": "NJ-Distress-Tracker/1.0 (public records research)"}, timeout=60)
        items = re.findall(r"<item>(.*?)</item>", r.text, re.S)
        print("RSS", u, r.status_code, r.headers.get("content-type"), len(r.text), "items", len(items))
        for it in items[:6]:
            print("  ITEM", re.sub(r"\s+", " ", it)[:400])
        pet = [it for it in items if re.search(r"Petition", it)]
        print("  PETITIONS", len(pet))
        for it in pet[:4]:
            print("  PET", re.sub(r"\s+", " ", it)[:400])
    except Exception as e:
        print("RSS ERROR", u, repr(e)[:200])

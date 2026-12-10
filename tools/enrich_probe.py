"""Run the contact lookup for one tracked property per given county through the new clerk clients."""
import json, logging, sys
sys.path.insert(0, ".")
logging.basicConfig(level=logging.INFO)
from tracker.db import DB
from tracker import clerks, enrich
from tracker.enrich_clients import AdapterClient
want = sys.argv[1:] or ["Mercer"]
db = DB("data/tracker.db")
rows = enrich.candidates(db, 5000, refresh_days=0)
for county in want:
    recs = [r for r in rows if r.get("county") == county][:2]
    print("COUNTY", county, len(recs))
    if county in ("Mercer", "Salem"):
        cid = {"Mercer": 1100, "Salem": 20}[county]
        ad = clerks.NewVisionAdapter(cid, county, clerks.NEWVISION_SITES[cid][1])
        raw = ad._post("api/search", {"Party": "PROVIDENT BANK", "MaxRows": 0, "RowsPerPage": 0, "StartRow": 0})
        print("RAW", json.dumps(raw[:2])[:1500] if isinstance(raw, list) else str(raw)[:300])
    else:
        client = enrich.OTHER_CLERKS[county]()
        ad = client.ad
        rows_ = client.search_name("WAWA INC" if county == "Gloucester" else "COASTAL GREENHOUSES LLC")
        import os; os.makedirs("probe_out", exist_ok=True)
        try:
            ad.page.screenshot(path=f"probe_out/en_{county}.png", full_page=True)
            open(f"probe_out/en_{county}.txt", "w").write(ad.page.inner_text("body"))
        except Exception as e: print("shot", e)
        print("NAMEROWS", len(rows_), [(r.instrument, r.doc_type, r.recorded, r.direct[:25], r.indirect[:25]) for r in rows_[:4]])
    client = client if county not in ("Mercer", "Salem") else AdapterClient(ad)
    for rec in recs:
        out = enrich.enrich_one(rec, client, max_docs=2)
        print("REC", rec["property_id"], rec.get("street"), "| owner", rec.get("defendant", "")[:60])
        print("  filings", len(out["owner"]["filings"]), "people", [p["name"] for p in out["owner"]["people"]][:5])
        print("  docs", json.dumps(out["documents"])[:600], "| notes", out["notes"])
        print("  loan", out["lender"].get("loan"))

"""Probe the Salem NewVision document API: why does api/document return 400?"""
import json, requests, sys
sys.path.insert(0, ".")
from tracker.press import BROWSER_UA
b = "https://clerkrecordsng.salemcountynj.gov/publicsearch/"
s = requests.Session(); s.headers["User-Agent"] = BROWSER_UA
r = s.get(b, timeout=60); print("home", r.status_code, dict(s.cookies))
rt = s.get(b + "api/document/doctypes", timeout=60); print("doctypes", rt.status_code, rt.headers.get("content-type"), rt.text[:600])
types = rt.json()
if isinstance(types, str):
    import json as _j; types = _j.loads(types)
if isinstance(types, dict): types = types.get("data") or list(types.values())[0]
flat = []
for d in types: flat += d.get("children") or [d]
codes = [d["value"] for d in flat if "LIS" in (d.get("name") or "").upper()][:3]
rows = s.post(b + "api/search", json={"MaxRows": 0, "RowsPerPage": 0, "StartRow": 0, "DocTypes": ",".join(codes),
                                     "FromDate": "20251101", "ToDate": "20251130"}, timeout=90).json()
print("rows", len(rows)); print(json.dumps(rows[0], indent=1)[:1500] if rows else "")
row = rows[0]
for label, body in [("space id", {"ID": " " + str(row.get("doc_id"))}), ("plain id", {"ID": str(row.get("doc_id"))}),
                    ("int id", {"ID": row.get("doc_id")}), ("file_num", {"ID": str(row.get("file_num"))}),
                    ("Id", {"Id": str(row.get("doc_id"))}), ("docid", {"DocId": str(row.get("doc_id"))})]:
    for hdr in [{}, {"Referer": b, "Origin": b.rstrip('/').rsplit('/publicsearch', 1)[0], "X-Requested-With": "XMLHttpRequest"}]:
        rr = s.post(b + "api/document", json=body, headers=hdr, timeout=60)
        print(label, bool(hdr), rr.status_code, rr.text[:200].replace("\n", " "))
# also any GET form
for p in [f"api/document/{row.get('doc_id')}", f"api/document?id={row.get('doc_id')}"]:
    rr = s.get(b + p, timeout=60); print("GET", p, rr.status_code, rr.text[:200])

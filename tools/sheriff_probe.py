"""Run the own-site sheriff readers live and print what they find; list Cape May PRESS doc types."""
import collections, logging, re, sys
sys.path.insert(0, ".")
logging.basicConfig(level=logging.INFO)
from tracker import sheriffs
from tracker.civilview import outcome_from_history

f = sheriffs.Fetcher()
for cid, r in sheriffs.default_readers().items():
    try:
        op, so = r.open(), r.sold()
        print("READER", cid, r.__class__.__name__, "open", len(op), "sold", len(so),
              collections.Counter(outcome_from_history(d.status_history)[0] for _, d in so))
        for row, d in op[:2]:
            print("  ", d.sheriff_number, d.sale_date, d.street, "|", d.city, "|", d.parcel_text, "|", d.upset, "|", d.plaintiff)
        if hasattr(r, "enrich") and op:
            d = r.enrich(op[0][1])
            print("   ad text:", d.description[:300])
    except Exception as e:  # noqa: BLE001
        print("READER", cid, "ERROR", repr(e)[:400])

from playwright.sync_api import sync_playwright
from tracker import clerks
with sync_playwright() as pw:
    b = pw.chromium.launch(headless=True)
    for ad in clerks.build_adapters({"lis_pendens_counties": [52]}, b):
        try:
            names = ad.client.doc_types()
            print("CAPEMAY TYPES", len(names), [n for n in names if re.search(r"LIS|PEND|FORECL|TAX|CERT|LIEN|REDEM", n, re.I)])
        except Exception as e:  # noqa: BLE001
            print("CAPEMAY ERROR", repr(e)[:400])
        ad.close()
    b.close()

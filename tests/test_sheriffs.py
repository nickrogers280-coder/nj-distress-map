from pathlib import Path

from tracker.civilview import outcome_from_history
from tracker.sheriffs import SUSSEX_OPEN, parse_sussex

FIX = Path(__file__).parent / "fixtures"


def test_sussex_rows_and_outcomes():
    rows = parse_sussex((FIX / "sussex_list.html").read_text())
    assert len(rows) == 5
    by = {r.status: (r, d) for r, d in rows}
    r, d = by["Open"]
    assert r.property_id.startswith("104-") and r.sheriff_number == d.sheriff_number
    assert d.upset and d.court_case.startswith("F-") and d.street and d.city
    assert d.extra["ad_url"].endswith(".pdf")
    assert outcome_from_history(by["Sold to Plaintiff"][1].status_history)[0] == "reo"
    assert outcome_from_history(by["Sold to 3rd Party Purchaser"][1].status_history)[0] == "third_party"
    assert outcome_from_history(by["Cancelled"][1].status_history)[0] == "cancelled"
    assert SUSSEX_OPEN.match("Bankruptcy Hold") and not SUSSEX_OPEN.match("Cancelled")


def test_ocean_pdf_text():
    from tracker.sheriffs import parse_ocean
    rows = parse_ocean((FIX / "ocean_list.txt").read_text())
    assert len(rows) >= 7
    r, d = rows[0]
    assert d.sheriff_number == "778683" and d.court_case == "F-008681-19"
    assert d.sale_date == "2026-12-15" and d.upset == 237004.59
    assert d.street == "168 ATTISON AVE" and d.city == "TOMS RIVER" and d.zip == "08753"
    assert d.parcel_text == "Block 20.31 Lot 8" and d.attorney_phone == "732-902-5399"
    assert rows[-1][0].status == "Cancelled" and "Lot 37,38,39,40,41" in rows[-1][1].parcel_text


def test_warren_dataset():
    from tracker.sheriffs import parse_warren, warren_status
    rows = parse_warren((FIX / "warren_list.html").read_text())
    assert rows and all(r.property_id.startswith("105-") for r, _ in rows)
    d = rows[0][1]
    assert d.parcel_text.startswith("Block ") and d.upset and d.court_case.startswith("F-")
    assert outcome_from_history([(warren_status("SOLD $100"), None)])[0] == "reo"
    assert outcome_from_history([(warren_status("SOLD $363,600"), None)])[0] == "third_party"
    assert outcome_from_history([(warren_status("CANCELLED"), None)])[0] == "cancelled"
    assert warren_status("BANKRUPTCY") == "Bankruptcy Hold" and warren_status("") == "Open"


def test_cover_page_block_lot():
    from tracker.lispendens import parse_lis_pendens
    t = ("THE FOLLOWING SECTION IS REQUIRED FOR DEEDS ONLY\n\nBlock: Lot:\n411.30 17\nMunicipality:\n\nGlassboro Boro\n\n"
         "Mailing Address of Grantee:\n633 Harper Drive, Glassboro, NJ 08028\n")
    info = parse_lis_pendens(t)
    assert (info["block"], info["lot"]) == ("411.30", "17")


def test_countyfusion_result_rows():
    from tracker.clerks import parse_countyfusion_rows
    rows = parse_countyfusion_rows((FIX / "countyfusion_results.html").read_text())
    assert len(rows) == 3
    r = rows[1]
    assert r["instrument"] == "751435" and r["inst_id"] == "2609423" and r["recorded"] == "11/25/2026"
    assert r["party1"].split("\n") == ["LAWRENCE VENUS W", "MIDLAND FUNDING LLC"]
    assert rows[2]["doc_type"] == "LIS PENDENS/FORECLOSURE"

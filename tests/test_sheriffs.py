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


def _capture(lines):
    import hashlib
    return "\n".join(["Title: x", *lines, f"CHECK {len(lines)} {hashlib.sha256(chr(10).join(lines).encode()).hexdigest()[:12]}"])


def test_browser_lists(tmp_path):
    import datetime as dt
    import json

    import pytest

    from tools.import_county_list import build, checked_lines
    from tracker.sheriffs import BrowserListReader, parse_mercer, parse_somerset
    som = ["LIST|somerset|December 17, 2026 at 2:23 pm|211",
           "SALE|14580|00/00/00|[Bankruptcy] 531 Route 22 West, Bridgewater",
           "SALE|14664|02/02/27|14 Johnson Road, Somerset",
           "SALE|14700|12/08/26|Sold for $1,000.00 to Plaintiff",
           "SALE|14999|02/09/27|1 New Street, Warren",
           "AD|14664|F-012324-25|CARRINGTON|RAHMEL JAMALBARR|Township of Franklin|360|30|14 JOHNSON ROAD SOMERSET|393,317.84|432,232.65|Powers Kirn",
           "AD|14580|F-011920-24|LEGACY|ALAN AUGUST|Township of Bridgewater|408|72|531 ROUTE 22 WEST BRIDGEWATER|314,162.08|352,386.55|KML"]
    body = checked_lines(_capture(som))
    with pytest.raises(ValueError):
        checked_lines(_capture(som).replace("14 Johnson", "41 Johnson"))
    doc = build(body, {"ads": {"14700": {"street": "100 SALVATORE COURT", "town": "Township of Bridgewater"}}}, "2026-12-17T23:00:00+00:00")
    (tmp_path / "somerset.json").write_text(json.dumps(doc))
    rd = BrowserListReader(103, "Somerset", parse_somerset, tmp_path, dt.date(2026, 12, 18))
    by = {r.sheriff_number: d for r, d in rd.open()}
    assert set(by) == {"14580", "14664"}            # 14999 waits until its ad is read
    assert by["14664"].city == "FRANKLIN" and by["14664"].parcel_text == "Block 360 Lot 30"
    assert by["14664"].sale_date == "2027-02-02" and by["14664"].upset == 432232.65
    assert by["14580"].latest_status == "Bankruptcy Hold" and by["14580"].sale_date is None
    assert outcome_from_history(rd.sold()[0][1].status_history)[0] == "reo"
    with pytest.raises(LookupError):
        BrowserListReader(103, "Somerset", parse_somerset, tmp_path, dt.date(2026, 12, 30)).open()
    with pytest.raises(ValueError):
        build(["LIST|somerset|x|50"], {"total": 211}, "now")

    mer = ["LIST|mercer|Thu, 20 Aug 2026 07:52:19 GMT|335|https://x/15431/1",
           "SALE|26001863|01/13/2027|Scheduled|F-1-26|1,000.00|455 W STATE STREET TRENTON, NJ 08618|BANK|COLONIAL LLC|973-575-0707",
           "SALE|26001490|01/13/2027|Scheduled|F-2-26|1,000.00|139 LAFAYETTE AVENUE TRENTON (HAMILTON TWP), NJ 08610|BANK|X|",
           "SALE|26000001|12/09/2026|SOLD 84,000.00|F-3-26|1.00|1 A STREET EWING, NJ 08638|BANK|Y|"]
    (tmp_path / "mercer.json").write_text(json.dumps(build(checked_lines(_capture(mer)), {}, "2026-12-17T23:00:00+00:00")))
    rd = BrowserListReader(101, "Mercer", parse_mercer, tmp_path, dt.date(2026, 12, 18))
    d = [d for _, d in rd.open()]
    assert [(x.street, x.city, x.zip) for x in d] == [("455 W STATE STREET", "TRENTON", "08618"), ("139 LAFAYETTE AVENUE", "HAMILTON TWP", "08610")]
    assert outcome_from_history(rd.sold()[0][1].status_history)[0] is None

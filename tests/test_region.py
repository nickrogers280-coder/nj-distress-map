from pathlib import Path

from tracker.region import ct, ny, pa
from tracker.region.store import RegionDB

FX = Path(__file__).parent / "fixtures"


def test_ct_town_list():
    rows = ct.parse_town((FX / "ct_town.html").read_text(), "Waterbury")
    assert rows[0]["posting_id"] == "61940"
    assert rows[0]["sale_type"] == "Commercial"
    assert rows[0]["address"].startswith("56 Vine Street")
    assert rows[0]["sale_date"] == "2026-12-19"


def test_ct_notice():
    n = ct.parse_notice((FX / "ct_notice.html").read_text())
    assert n["plaintiff"] == "GREENE STREET FUNDING TRUST II"
    assert n["defendant"].startswith("56 VINE WATERBURY LLC")
    assert n["deposit"] == 28500.0
    assert n["committee"] == "TERRENCE M.WYNNE"
    assert n["committee_phone"] == "(203) 258-2262"


def test_ct_classify():
    assert ct.classify("Commercial", {"State_Use": "3030", "State_Use_Description": "MIXED USE M94"}, "")[1] == "4A"
    assert ct.classify("Residential", {"State_Use": "1110", "State_Use_Description": "APT 5-12 UNITS"}, "")[1] == "4C"
    assert ct.classify("Commercial", {"State_Use": "100", "State_Use_Description": "Residential"}, "")[0] == "possible"
    assert ct.classify("Residential", {"State_Use": "101", "State_Use_Description": "Single Family"}, "")[0] is None


def test_pa_address():
    assert pa.split_pa_address("2321 NORTH BROAD STREET PHILADELPHIA PA 19132") == ("2321 North Broad Street", "PHILADELPHIA", "19132")
    assert pa.split_pa_address("1827 Fairview Avenue Willow Grove PA 19090")[1] == "WILLOW GROVE"
    cat, f, _ = pa.classify_desc("C - RETAIL AND SHOP", "")
    assert cat == "target" and f["pa_group"] == "Commercial" and f["prop_class"] == "Commercial" and f["class_label"] == "Retail And Shop"
    assert pa.classify_desc("I - WAREHOUSE", "")[1]["pa_group"] == "Industrial"
    assert pa.classify_desc("R-Single Family", "ABC LLC")[0] is None


NY_NOTICE = """FRANKLIN COUNTY\n\nFORECLOSURE NOTICE\n\nNOTICE OF SALE\n\nSUPREME COURT OF THE STATE OF NEW YORK, COUNTY OF Franklin , Polish & Slavic Federal Credit Union , Plaintiff, vs . T.A.J. Motel Corporation D/B/A Pine Terrace Motel and Resort , ET AL., Defendant(s), INDEX NO. E2024-816.\n\nPursuant to the Corrective Judgment of Foreclosure and Sale dated November 5, 2026, and duly entered on November 5, 2026, I, the undersigned Referee, will sell at public auction at the Franklin County Courthouse, 355 West Main Street, Malone, NY 12953, on January 14, 2027 at 11:00 a.m., premises known as 1616 State Route 30, Tupper Lake, NY 12986. Said property being in the Town of Altamont, Section 510, Block 1 and Lot 32. The approximate amount due under the Judgment is $520,895.53 (as of February 25, 2026), plus interest.\n\nMatthew H. McArdle, Esq., Referee\n\nMoritt Hock & Hamroff LLP, 400 Garden City Plaza, Garden City, New York 11530, Attorneys for Plaintiff"""


def test_ny_notice():
    p = ny.parse_notice(NY_NOTICE)
    assert p["county"] == "Franklin"
    assert p["plaintiff"] == "Polish & Slavic Federal Credit Union"
    assert p["defendant"].startswith("T.A.J. Motel Corporation")
    assert p["court_case"] == "E2024-816"
    assert p["sale_date"] == "2027-01-14" and p["sale_time"] == "11:00AM"
    assert p["address"] == "1616 State Route 30, Tupper Lake, NY 12986"
    assert p["sbl"] == "510-1-32"
    assert p["judgment"] == 520895.53
    assert p["referee"] == "Matthew H. McArdle"
    assert ny.split_ny_address(p["address"]) == ("1616 State Route 30", "Tupper Lake", "12986")
    assert ny.classify("414", "", "")[1] == "4A" and ny.classify("411", "", "")[1] == "4C"
    assert ny.classify("210", "X LLC", "")[0] is None
    assert ny.classify(None, "", NY_NOTICE)[0] == "possible"


def test_store_changes(tmp_path):
    db = RegionDB(tmp_path / "r.db")
    base = {"property_id": "ct:1", "category": "target", "sale_date": "2027-01-01", "latest_status": "Scheduled", "street": "1 Main"}
    s1 = db.merge("CT", "src", [base], "2026-12-01T00:00:00+00:00", True)
    assert s1["new"] == 1 and s1["baseline"]
    s2 = db.merge("CT", "src", [{**base, "sale_date": "2027-02-01"}], "2026-12-02T00:00:00+00:00", True)
    assert s2["changed"] == 1
    db.merge("CT", "src", [{**base, "property_id": "ct:2"}], "2026-12-03T00:00:00+00:00", True)
    kinds = [r[0] for r in db.conn.execute("SELECT kind FROM alerts ORDER BY id")]
    assert kinds == ["new", "sale_date", "new", "closed"]
    out = tmp_path / "m.json"
    assert db.export("CT", out)["properties"] == 2

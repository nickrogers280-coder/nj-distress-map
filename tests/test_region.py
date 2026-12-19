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
    assert ct.classify("Commercial", {"State_Use": "3030", "State_Use_Description": "MIXED USE M94"}, "")[1] == "Commercial"
    assert ct.classify("Residential", {"State_Use": "1110", "State_Use_Description": "APT 5-12 UNITS"}, "")[1] == "Apartments"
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
    assert ny.classify("414", "", "")[1] == "414" and ny.classify("411", "", "")[1] == "411"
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


def test_pa_countysuite_rows():
    from tracker.region import pa_countysuite as cs
    html = """<table><tr><th>Case No.</th></tr><tr> <td class="ws-nw"> 2026-SU-000864 </td> <td class="ws-w"> ROCKET MORTGAGE, LLC<br/> vs. <br/>CRAWFORD, ROBERT W. </td>
    <td class="ws-w"> MCCALLA RAYMER<br/>445-207-4041 </td> <td class="ws-w"> 1435 ROUNDTOP ROAD<br/>LEWISBERRY, PA 17339<br/>WARRINGTON TOWNSHIP </td>
    <td class="ta-r"> $124,036.51 </td> <td class="ws-w"> Postponed<br/>(1/18/2027) </td> <td><a href="/Sheriff.SaleListing/PropertySales/Poster/542635">x</a></td></tr></table>"""
    r = cs.parse_rows(html)[0]
    assert r["plaintiff"] == "ROCKET MORTGAGE, LLC" and r["defendant"] == "CRAWFORD, ROBERT W."
    assert r["judgment"] == 124036.51 and r["status"] == "Postponed" and r["status_date"] == "2027-01-18"
    assert r["muni"] == "WARRINGTON TOWNSHIP" and r["poster"].endswith("/542635")
    opts = '<select class="form-control" id="SaleId" name="SaleId"><option value="181">Monday, December 7, 2026</option><option selected="selected" value="189">Monday, April 5, 2027</option></select>'
    assert cs.sale_dates(opts) == [("181", "2026-12-07"), ("189", "2027-04-05")]


def test_pa_bid4assets_grid():
    from tracker.region import pa_b4a
    html = 'x "data":{"Data":[{"AuctionID":1,"Address":"622 E GAY ST, WEST CHESTER PA 19380","IsStayed":true,"CustomStayedStatusLabel":"Stayed"}],"Total":1} y'
    rows = pa_b4a._grid(html)
    assert rows[0]["AuctionID"] == 1 and pa_b4a.status_of(rows[0]) == "Stayed"
    assert pa_b4a.sale_dates('<select id="SelectedSaleDateId" name="x"><option value="">Select</option><option value="20270121">Jan</option></select>') == ["20270121"]


def test_pa_parcel_classes():
    from tracker.region.pa_parcels import COUNTY, PAParcels, group_for, letter_class
    assert letter_class("C") == "Commercial" and letter_class("I") == "Industrial" and letter_class("R") == "Residential"
    assert group_for("Commercial", "APART 5-19") == "Apartments" and group_for("Residential", "R-10") is None
    assert PAParcels._props("Dauphin", COUNTY["Dauphin"], {"py_used_co": "C01"})["group"] == "Commercial"
    assert PAParcels._props("Chester", COUNTY["Chester"], {"CLASS": "C", "LUC": "C-30", "LOC_ADDRES": "622 E GAY ST"})["street"] == "622 E Gay St"


def test_allegheny_groups():
    from tracker.region.pa_courts import allegheny_group
    assert allegheny_group({"CLASSDESC": "COMMERCIAL", "USEDESC": "HOTELS"}) == "Commercial"
    assert allegheny_group({"CLASSDESC": "COMMERCIAL", "USEDESC": "APART: 5-19 UNITS"}) == "Apartments"
    assert allegheny_group({"CLASSDESC": "INDUSTRIAL", "USEDESC": "WAREHOUSE"}) == "Industrial"
    assert allegheny_group({"CLASSDESC": "RESIDENTIAL", "USEDESC": "SINGLE FAMILY"}) is None
    assert allegheny_group({"CLASSDESC": "COMMERCIAL", "USEDESC": "VACANT COMMERCIAL LAND"}) is None


def test_ma_classes_and_notices():
    from tracker.region.ma import parse_snippet, parse_results, split_ma
    from tracker.region.ma_parcels import ma_group
    assert ma_group("3400") == ("Commercial", "Commercial") and ma_group("1120") == ("Apartments", "Residential")
    assert ma_group("4010")[0] == "Industrial" and ma_group("3900")[0] is None and ma_group("1010")[0] is None
    assert ma_group("0130") == ("Commercial", "Mixed use")
    s = parse_snippet("NOTICE OF MORTGAGEE’S SALE OF REAL ESTATE Premises: 37 Chilmark Street, Worcester, MA 01604 By virtue and in "
                      "execution of the Power of Sale contained in a certain mortgage given by ABC Realty LLC to Rockland Trust Company, dated")
    assert s["premises"] == "37 Chilmark Street, Worcester" and s["mortgagor"] == "ABC Realty LLC" and s["lender"] == "Rockland Trust Company"
    assert split_ma("6 State Street Wilmington") == ("6 State Street", "Wilmington")
    html = ('<input type="hidden" name="x$hdnPKValue" id="y_hdnPKValue" value="939167"></td> <td><div class="left"><strong>Worcester '
            'Telegram &amp; Gazette</strong><br> Monday, December 14, 2026</div></td></tr><tr><td colspan="3" class="b"> NOTICE OF '
            'MORTGAGEE’S SALE <em>click \'view\' to open the full text.</em></td>')
    r = parse_results(html)[0]
    assert r["id"] == "939167" and r["published"] == "2026-12-14" and r["publication"] == "Worcester Telegram & Gazette"


# ---- Delaware ----
def test_de_kent_groups():
    from tracker.region.de import kent_group
    assert kent_group("Retail") == "Commercial"
    assert kent_group("Office - General") == "Commercial"
    assert kent_group("Industrial - Warehousing") == "Industrial"
    assert kent_group("Apartment (5-19)") == "Apartments"
    assert kent_group("Retail - Vacant Land") is None
    assert kent_group("Single Family Dwelling") is None
    assert kent_group("Agricultural w/ Commercial ") == "Commercial"
    assert kent_group("Agricultural - Farms - Poultry") is None


def test_de_sussex_zones():
    from tracker.region.de import sussex_group
    assert sussex_group("C-1") == "Commercial"
    assert sussex_group("CR-1") == "Commercial"
    assert sussex_group("B-2") == "Commercial"
    assert sussex_group("LI-2") == "Industrial"
    assert sussex_group("C-5") == "Industrial"
    assert sussex_group("AR-1") is None
    assert sussex_group("GR") is None


def test_de_owner_entity_and_address():
    from tracker.region.de import first_party_entity, split_de_address
    assert first_party_entity("GIBSON PROPERTIES LLC AND VERNON FRANCIS")
    assert not first_party_entity("SHANNON N PHILLIPS; AND UNITED STATES OF AMERICA")
    assert not first_party_entity("RICKY L. WALTON & GOODLEAP, LLC")
    assert first_party_entity("THE HORSEY FAMILY, L.L.C. AND DAVID G. HORSEY")
    assert split_de_address("23335 ZOAR ROAD Georgetown DE 19947") == ("23335 Zoar Road", "GEORGETOWN", "19947")
    assert split_de_address("*18 THORN COURT NEW CASTLE DE 19720") == ("18 Thorn Court", "NEW CASTLE", "19720")


# ---- Maryland ----
def test_md_groups():
    from tracker.region.md import md_group
    assert md_group("C", "30000") == "Commercial"
    assert md_group("C", "50000") == "Industrial"
    assert md_group("I", "55000") == "Industrial"
    assert md_group("M", "01500") == "Apartments"
    assert md_group("C", "01000") == "Apartments"
    assert md_group("CR", "00010") is None
    assert md_group("R", None) is None
    assert md_group("EC", "80000") is None


def test_md_address_and_county():
    from tracker.region.md import jurs_code, parse_address
    a = parse_address("HUD SALE: 114 Jackpine Drive, Pasadena, MD 21122  - ALL DEPOSITS MUST BE MADE OUT TO HUD")
    assert a["num"] == 114 and a["name_key"] == "JACKPINE" and a["city"] == "Pasadena" and a["zip"] == "21122"
    b = parse_address("1007 North Washington Street, Baltimore, 21205")
    assert b["num"] == 1007 and b["name_key"] == "WASHINGTON"
    c = parse_address("7604 North Arbory Way, Unit 102, Laurel, MD 20707")
    assert c["unit"] == "Unit 102" and c["city"] == "Laurel"
    assert parse_address("444 Lamont Street NW, Washington, DC 20010") is None
    assert jurs_code("Baltimore City") == "BACI" and jurs_code("Baltimore County") == "BACO"
    assert jurs_code("Prince George's County") == "PRIN" and jurs_code("St Marys County") == "STMA"
    assert jurs_code("District of Columbia") is None


def test_md_tidewater_parse():
    from tracker.region.md import parse_tidewater
    html = """<div class="us-block"><div class="us-block-header"><span id="x_lblDate_0">12/15/26</span><span id="x_lblName_0">Anne Arundel County</span></div>
    <div class="us-sales-block"><div class="us-sale-item us-sale-header"><div class="us-sale-address"> Address </div></div>
    <div class="us-sale-item"><input type="hidden" id="a_hdnCancelled_0" value="0"/><div class="us-sale-time"> 10:00 AM </div>
    <div class="us-sale-address"><table><tr><td></td><td><span>7410 Osprey Landing Drive, Glen Burnie, MD 21060</span></td></tr></table></div>
    <div class="us-sale-deposit"> <span>$37,000.00</span></div><div class="us-sale-client"><span>CGD</span></div></div>
    <div class="us-sale-item"><input type="hidden" id="a_hdnCancelled_1" value="1"/><div class="us-sale-time">10:00 AM</div>
    <div class="us-sale-address"><span>1 Main St, Annapolis, MD 21401</span></div></div></div></div>"""
    rows = parse_tidewater(html)
    assert len(rows) == 2
    assert rows[0]["sale_date"] == "2026-12-15" and rows[0]["county"] == "Anne Arundel County"
    assert rows[0]["deposit"] == "$37,000.00" and not rows[0]["cancelled"] and rows[1]["cancelled"]


def test_delco_list_parse():
    from tracker.region.pa_delco import parse_list
    t = """                         Real Estate Sale for December 18, 2026

No.             Sold For      Location              Term & No.   Name                                  Debt          Attorney

1.                            Aston Twp.            26-003154     Michael Tomlinson                    $161,278.99   RAS Citron PLLC
                              7 Hurford Place,,                   Nicole Tomlinson                     $16,127.90
STAYED

2.                            Upper Darby Twp.      25-002586A    RPJS Investments LLC                 $216,118.18   Stern & Eisenberg PC
                              322 Upland Way,                                                          $3,000.00
CONTINUED TO FEBRUARY 19 2027 (1/60)
"""
    e = parse_list(t)
    assert len(e) == 2
    assert e[0]["address"] == "7 Hurford Place" and e[0]["status"] == "Stayed" and e[0]["muni"] == "Aston"
    assert e[1]["defendant"] == "RPJS Investments LLC" and e[1]["sale_date"] == "2027-02-19" and e[1]["debt"] == 216118.18


def test_allegheny_sheriff_parse_and_parid():
    from tracker.region.pa_allegheny_sheriff import _street, parid, parse_list
    assert parid("133-H-293") == "0133H00293000000" and parid("176-l-104") == "0176L00104000000"
    t = """                                                             SHERIFF'S SALE PROPERTY LISTING
    Date of Sale:             Monday, January 4, 2027
    Sale          Case Number                        Sale Type                                      Status                                Tracts            Cost & Tax Bid     Svs   3129.2 3129.3   OK
  51JAN22    GD-19-016470        Real Estate Sale - Sci Fa Sur Tax Lien                  Postponed to 3/1/2027                           1                $62,455.91
Plaintiff(s):                        Attorney for the Plaintiff:          Defendant(s):                                        Property                     Municipality    Parcel/Tax ID:
Munhall Borough                      LEGAL TAX SERVICE                    Vision TCS Contracting                               4101 SUPERIOR ST             Munhall         133-H-293
                                                                                                                               HOMESTEAD, PA 15120

Comments: NEED O/C
"""
    e = parse_list(t)[0]
    assert e["case"] == "GD-19-016470" and e["status"] == "Postponed" and e["sale_date"] == "2027-03-01"
    assert e["defendant"] == "Vision TCS Contracting" and e["parcel"] == "133-H-293" and e["city_line"] == "HOMESTEAD, PA 15120"
    assert _street("5631 BAUM BOULEVARD - 8TH WARD - COMMERCIAL 5607 BAUM BLVD") == "5631 Baum Boulevard"


def test_pa_notice_parse_and_class():
    from tracker.region.pa_notices import classify, parse_notice
    t = """By virtue of a Writ of Execution filed to No. 664-Civil-2026 - NBT Bank, NA vs. Michael P. Cron, owner of property situate in the City of Scranton, Lackawanna County, Pennsylvania,
being: 1813 Ash Street. Scranton, PA 18510.
Assessed Map#: 15707-010-009
Assessed Value figure: $109,000
Improvements thereon: Residential Dwelling
Sheriff to collect: $35,485.77
"""
    d = parse_notice(t)
    assert d["address"].startswith("1813 Ash Street") and d["parcel"] == "15707-010-009" and d["debt"] == 35485.77
    assert classify(d["improvements"], "Michael P. Cron")[0] is None
    assert classify("improved real estate consisting of: Mixed use (2nd floor apartments, bar on street level)", "X")[0] == "Commercial"
    assert classify("", "ABC Holdings LLC")[0] == ""


def test_allegheny_mixed_use_is_commercial():
    from tracker.region.pa_courts import allegheny_group
    assert allegheny_group({"CLASSDESC": "COMMERCIAL", "USEDESC": "RETL/APT'S OVER"}) == "Commercial"
    assert allegheny_group({"CLASSDESC": "COMMERCIAL", "USEDESC": "APART: 5-19 UNITS"}) == "Apartments"


def test_small_county_lists():
    from tracker.region.pa_lists import parse_mercer, parse_union, parse_wyoming
    m = parse_mercer("""updated Tuesday, November 17, 2026 8:06 AM
-----------------------------------------
      Writ of Execution Number                 2026-1972
                         Status                SALE
              Property known as                1205 NEGLEY STREET, FARRELL PA 16121
                      Judgment                 $532,168.34
                   Defendant(s)                KASAGRANDE LLC
        Attorney for the Plaintiff             ECKERT SEAMANS
                         Plaintiff             WILDCAT LENDING FUND TWO, LP
-----------------------------------------""")[0]
    assert m["street"] == "1205 Negley Street" and m["city"] == "FARRELL" and m["plaintiff"] == "WILDCAT LENDING FUND TWO, LP"
    w = parse_wyoming("Sale Date,Time,Defendant,Parcel_No,Address,Municipality,Acres,Judgement,Attorney,Status\n"
                      '12/31/2026,10:00 AM,ELY,14-015.0-121,710 DERWIN ROAD MONROE TWP PA 18636,MONROE TWP ,1.00,"$82,677.46",RAS,ACTIVE\n')[0]
    assert w["street"] == "710 Derwin Road" and w["zip"] == "18636" and w["sale_date"] == "2026-12-31"
    u = parse_union("JANUARY 13, 2027 AT 1:30 P.M\n\nBRANDON SNYDER        THE MANLEY LAW FIRM        808 WHITE DEER PIKE, WHITE DEER\n")
    assert u[0]["sale_date"] == "2027-01-13" and u[0]["street"] == "808 White Deer Pike"


def test_ny_tax_groups():
    from tracker.region.ny_tax import group_of
    assert group_of(411) == "Apartments" and group_of(464) == "Commercial" and group_of(710) == "Industrial"


def test_nassau_lien_parse():
    from tracker.region.ny_tax import parse_nassau_liens
    txt = ("    CERT          Memo Amount      Amount          Total REDM Date   Parcel ID             Group Lot  ClassT/S   Status\n"
           "    2025001790       2,116.83        0.00       2,116.83             01001  00050                     4    2 007 OPEN\n"
           "    1985001244         172.56        0.00         172.56 07/25/1988  01  P  01570                                FULLY REDEEMED\n")
    r = parse_nassau_liens(txt)
    assert r == [{"cert": "2025001790", "total": 2116.83, "parid": "01001  00050", "tax_class": "4"}]


def test_pa_lawrence_improvements_regex():
    from tracker.region.pa_notices import improvements
    assert improvements("THE IMPROVEMENTS THEREON ARE: Residential Dwelling\nREAL DEBT") == "Residential Dwelling"
    assert improvements("Improvements erected thereon: Commercial building\n") == "Commercial building"


def test_ct_tax_sales_parse():
    from tracker.region.ct_tax import parse_upcoming, split_tax_address, parse_notice
    html = """<div id="main-content"><p>MUNICIPALITY: Town of Clinton</p><p>AUCTION DATE: 10:00 a.m. on February 23, 2027</p>
    <p>LOCATION: Clinton Town Hall, 54 East Main Street, Clinton CT</p>
    <p><a href="https://cttaxsales.com/wp-content/uploads/2026/12/9-15-John-Street-Clinton-CT.pdf">9-15 John Street, Clinton CT</a></p></div>"""
    rows = parse_upcoming(html)
    assert rows == [{"municipality": "Town of Clinton", "sale_date": "2027-02-23", "sale_time": "10:00 a.m.",
                     "sale_place": "Clinton Town Hall, 54 East Main Street, Clinton CT", "address": "9-15 John Street, Clinton CT",
                     "notice_url": "https://cttaxsales.com/wp-content/uploads/2026/12/9-15-John-Street-Clinton-CT.pdf"}]
    assert split_tax_address("35 Grove Street a/k/a 35-37 Grove Street, Vernon CT") == ("35 Grove Street", "Vernon")
    assert split_tax_address("16 Beverly Road, Vernon and 5 Laurel Road, Bolton CT") == ("16 Beverly Road", "Vernon")
    assert split_tax_address("70 Old Town Road, Unit 301, Vernon CT") == ("70 Old Town Road", "Vernon")
    n = parse_notice("LEVYING MUNICIPALITY: Town of Clinton\nDELINQUENT TAXPAYER: 9-15 John Street LLC\nTOTAL AMOUNT DUE: $350,856.53 through November 30, 2026\n")
    assert n["amount"] == 350856.53 and n["taxpayer"] == "9-15 John Street LLC" and n["amount_through"] == "November 30, 2026"


def test_de_personal_property():
    from tracker.region.de import personal_property
    assert personal_property({"address": ""}, {"description": "2015 WORK VAN (LIEN-ALLY) TAG# CL1 VIN# 1FT"})
    assert not personal_property({"address": "99 Peoples Drive Newark DE"}, {"description": "ALL that certain lot"})


def test_pa_reo_lender_detection():
    from tracker.region.pa_reo import LENDER, servicer_at, _same_party
    assert servicer_at("2340   Collins Ave  Ste 700, Miami Fl 33139") and servicer_at("8950 CYPRESS WATERS BLVD, COPPELL TX")
    assert not servicer_at("1256 FRANKLIN AVE, PITTSBURGH PA")
    for g in ["JPMORGAN CHASE BANK NATIONAL ASSOCIATION", "VMC REO LLC", "WFCM 2018-C45 Parkway Center Drive LLC",
              "WILMINGTON SAVINGS FUND SOCIETY FSB", "TRUMARK FINANCIAL CREDIT UNION", "BTC GTP SPV LP"]:
        assert LENDER.search(g), g
    for g in ["ALPHA LOTS LLC", "BUTNIK YONATAN", "PHILLY PROPERTY HOLDINGS LLC"]:
        assert not LENDER.search(g), g
    assert _same_party("JPMORGAN CHASE BANK NATIONAL A", "JPMORGAN CHASE BANK NATIONAL ASSOCIATION")

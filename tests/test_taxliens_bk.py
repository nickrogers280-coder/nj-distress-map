from tracker import bankruptcy, taxliens


def test_tsc_type_names():
    for t in ["TAX SALE CERTIFICATE", "TAX SALE CERTIFICATE - MUNICIPAL", "Tax Sale Certificate"]:
        assert taxliens.TSC_RE.search(t), t
    for t in ["TAX SALE CERTIFICATE CANCELLATION", "ASSIGNMENT OF TAX SALE CERTIFICATE", "DISCHARGE OF TAX SALE CERT"]:
        assert not taxliens.TSC_RE.search(t), t
    for t in ["REDEMPTION OF TAX SALES", "REDEMPTION/TSC", "TAX SALE CERTIFICATE CANCELLATION", "CANCEL TAX SALE",
              "MUNICIPAL-CERTIFICATE OF REDEMPTION", "DISCHARGE OF TAX SALE CERT"]:
        assert taxliens.REDEEM_RE.search(t), t


def test_certificate_reading_and_parties():
    text = ("CERTIFICATE OF TAX SALE  Certificate No. 24-00123\nSale held on October 15, 2024\n"
            "Block 229 Lot 4 commonly known as 540 39th Street\nfor the sum of $48,211.55 being the amount")
    info = taxliens.read_certificate(text)
    assert info["cert_number"] == "24-00123" and info["amount"] == 48211.55 and info["block"] == "229" and info["lot"] == "4"
    holder, owner = taxliens._parties({"defendants": ["540 39TH STREET HOLDINGS LLC"], "plaintiffs": ["TOWER DB XIV LLC"]})
    assert holder == "TOWER DB XIV LLC" and owner == "540 39TH STREET HOLDINGS LLC"
    holder, owner = taxliens._parties({"defendants": ["L&E MGMT", "SPRINGFIELD TWP"], "plaintiffs": ["PRO CAP"]})
    assert holder == "PRO CAP" and owner == "L&E MGMT"
    holder, owner = taxliens._parties({"defendants": ["BEFORE AND AFTER PROPERTIES LLC", "WSFS CUST FOR CCI FIRSTRUST"], "plaintiffs": []})
    assert holder == "WSFS CUST FOR CCI FIRSTRUST" and owner == "BEFORE AND AFTER PROPERTIES LLC"


def test_bankruptcy_name_match(monkeypatch):
    assert bankruptcy.norm("540 39th Street Holdings, L.L.C.") == bankruptcy.norm("540 39TH STREET HOLDINGS LLC")

    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"results": [{"caseName": "540 39th Street Holdings LLC", "docketNumber": "25-11111", "dateFiled": "2025-03-04",
                                 "chapter": 11, "docket_absolute_url": "/docket/1/x/"},
                                {"caseName": "Smith v. 540 39th Street Holdings LLC", "docketNumber": "25-0200", "dateFiled": "2025-05-01"}]}

    class S:
        def get(self, *a, **k):
            return R()
    hits = bankruptcy.search("540 39TH STREET HOLDINGS LLC", S())
    assert [h["docket_number"] for h in hits] == ["25-11111"] and hits[0]["chapter"] == "11"


def test_bankruptcy_rss_ingest_and_match(tmp_path):
    from datetime import date
    from tracker.db import DB
    db = DB(tmp_path / "t.db")
    xml = ("<rss><item><title>26-23760 540 39th Street Holdings LLC </title><link>https://ecf.njb.uscourts.gov/cgi-bin/DktRpt.pl?1</link>"
           "<description>Type: bk Office: 2 Chapter: 11 [Voluntary Petition (Chapter 11)] 1</description>"
           "<pubDate>Wed, 09 Dec 2026 19:48:30 GMT</pubDate></item>"
           "<item><title>25-14178- Edmund M. Betty, Jr. </title><link>x</link><description>Type: bk Chapter: 13 [Hearing]</description>"
           "<pubDate>Wed, 09 Dec 2026 19:59:57 GMT</pubDate></item></rss>")
    assert bankruptcy.ingest_rss(db, xml=xml) == {"items": 2, "new_cases": 2}
    db.conn.executescript(bankruptcy.SCHEMA)
    assert bankruptcy.match_rss(db, ["540 39TH STREET HOLDINGS LLC", "OTHER LLC"], date(2026, 12, 9)) == 1
    r = db.conn.execute("SELECT docket_number, date_filed, chapter FROM bankruptcies").fetchone()
    assert tuple(r) == ("26-23760", "2026-12-09", "11")

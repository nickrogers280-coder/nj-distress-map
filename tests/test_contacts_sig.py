from tracker.contacts import parse_document


def test_signer_under_signature_scrawl():
    t = ("IN WITNESS WHEREOF, Mortgagor has caused this Mortgage to be duly executed\n\n"
         "WITNESS/ATTEST: 83-89 Roosevelt Ave LLC\n\nBy: Qu~~ J - Geen\nAvrohom P. Green, Manager\n")
    s = parse_document(t).signers
    assert s and s[0]["name"] == "Avrohom P. Green" and s[0]["title"] == "Manager"

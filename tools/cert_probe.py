"""Check that county sites with incomplete certificate chains open through Http's intermediate fetch."""
import logging, os, ssl, sys
sys.path.insert(0, ".")
logging.basicConfig(level=logging.INFO)
from tracker.region.common import Http
os.makedirs("probe_out", exist_ok=True)
out = []
for u in ["https://sheriffsale.blairco.org/sheriff.salelisting", "https://sheriff.co.venango.pa.us/Sheriff.SaleListing"]:
    host = u.split("/")[2]
    try:
        pem = ssl.get_server_certificate((host, 443), timeout=20)
        from cryptography import x509
        c = x509.load_pem_x509_certificate(pem.encode())
        out.append(f"{host}: subject={c.subject.rfc4514_string()} issuer={c.issuer.rfc4514_string()} not_after={c.not_valid_after_utc}")
        try:
            san = c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
            out.append(f"  SAN={san}")
        except Exception as e:
            out.append(f"  SAN err {e}")
    except Exception as e:
        out.append(f"{host}: cert read failed {e}")
    try:
        r = Http(delay=0.2).get(u)
        out.append(f"  GET ok {r.status_code} {len(r.text)}")
    except Exception as e:
        out.append(f"  GET failed {e}")
open("probe_out/certs.txt", "w").write("\n".join(out))
print("\n".join(out))

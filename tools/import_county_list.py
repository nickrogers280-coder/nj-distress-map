"""Check and store a county list read in the browser (see tools/county_lists.js).

    python tools/import_county_list.py capture.txt     # the page text, from LIST| to CHECK
    python tools/import_county_list.py --known-ads     # Somerset sales whose ad is already stored
    python tools/import_county_list.py --mercer-pdf    # address of the Mercer PDF already stored
    python tools/import_county_list.py --unchanged mercer   # looked today; the county's file is the same

Writes data/county_lists/<county>.json. Refuses the capture if a line is missing or altered, or if
the list is suddenly less than half its previous size.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker.sheriffs import _DONE  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "data" / "county_lists"
AD = ["docket", "plaintiff", "defendant", "town", "block", "lot", "street", "judgment", "upset", "attorney"]
MERCER = ["date", "status", "docket", "upset", "address", "plaintiff", "defendant", "phone"]


def checked_lines(text: str) -> list[str]:
    lines = [re.sub(r"\s+", " ", l).strip() for l in text.splitlines() if l.strip()]
    start = next((i for i, l in enumerate(lines) if l.startswith("LIST|")), None)
    end = next((i for i, l in enumerate(lines) if l.startswith("CHECK ")), None)
    if start is None or end is None:
        raise ValueError("capture must run from the LIST| line to the CHECK line")
    body = lines[start:end]
    _, n, digest = lines[end].split()
    if len(body) != int(n):
        raise ValueError(f"expected {n} lines, got {len(body)}")
    if hashlib.sha256("\n".join(body).encode()).hexdigest()[:12] != digest:
        raise ValueError("check code doesn't match: a line was altered in copying")
    return body


def build(body: list[str], old: dict, now: str) -> dict:
    head = body[0].split("|")
    county = head[1]
    doc = {"county": county, "read_at": now, "updated": head[2], "sales": {}}
    if county == "somerset":
        doc["total"] = int(head[3])
        doc["ads"] = dict(old.get("ads", {}))
        for l in body[1:]:
            f = l.split("|")
            if f[0] == "SALE":
                doc["sales"][f[1]] = [f[2], f[3]]
            elif f[0] == "AD":
                doc["ads"][f[1]] = dict(zip(AD, f[2:]))
            elif f[0] == "ADFAIL":
                print(f"ad {f[1]} not read: {f[2]}")
        doc["ads"] = {k: v for k, v in doc["ads"].items() if k in doc["sales"]}
    elif county == "mercer":
        doc["total"], doc["pdf"] = int(head[3]), head[4]
        for l in body[1:]:
            f = l.split("|")
            doc["sales"][f[1]] = dict(zip(MERCER, f[2:]))
    else:
        raise ValueError(f"unknown county {county}")
    size = lambda d: d.get("total") or len(d.get("sales", {}))
    if size(doc) == 0 or size(doc) < size(old) / 2:
        raise ValueError(f"list has {size(doc)} sales, was {size(old)}: not stored")
    return doc


def need_ads(doc: dict) -> list[str]:
    return [n for n, (_, s) in doc["sales"].items() if not _DONE.match(s) and n not in doc.get("ads", {})]


def main(argv: list[str]) -> int:
    if argv == ["--known-ads"]:
        p = OUT / "somerset.json"
        print(json.dumps(list(json.loads(p.read_text()).get("ads", {})) if p.exists() else [], separators=(",", ":")))
        return 0
    if argv == ["--mercer-pdf"]:
        p = OUT / "mercer.json"
        print(json.loads(p.read_text())["pdf"] if p.exists() else "none")
        return 0
    if argv[:1] == ["--unchanged"]:
        p = OUT / f"{argv[1]}.json"
        doc = json.loads(p.read_text())
        doc["read_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        p.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        print(f"{argv[1]}: still the list dated {doc['updated']}")
        return 0
    body = checked_lines(Path(argv[0]).read_text())
    path = OUT / f"{body[0].split('|')[1]}.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    doc = build(body, old, datetime.now(timezone.utc).isoformat(timespec="seconds"))
    OUT.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    print(f"{doc['county']}: {len(doc['sales'])} sales stored, county list dated {doc['updated'] or 'unknown'}")
    if doc["county"] == "somerset":
        print("ads still to read:", json.dumps(need_ads(doc)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

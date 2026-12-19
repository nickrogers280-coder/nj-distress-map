"""Pennsylvania tax distress before any sale: Allegheny County tax liens and delinquent county taxes.

Allegheny County publishes, as open data on WPRDC:
* every municipal / school district / county tax lien filed with the Dept. of Court Records, with its
  satisfaction status and any lien buyer (assignee), and
* the Treasurer's delinquent county real estate taxes, per parcel and bill year.

Commercial / industrial / 5+ apartment parcels (county class) with $10,000+ unpaid since 2019 become
"Tax lien" pins: an early-warning layer, ahead of a tax upset sale or sheriff sale. (Philadelphia no
longer publishes per-property delinquencies; its tax-delinquent properties reach the map when the
city lists them for sheriff sale.)
"""
from __future__ import annotations

import logging
import re

from .common import Http
from .pa import pa_class_fields
from .pa_courts import ALLEGHENY_ASSESS, ALLEGHENY_PARCEL_PAGE, ASSESS_FIELDS, _mdY, _outlines, _sql, allegheny_group

log = logging.getLogger(__name__)

LIENS = "65d0d259-3e58-49d3-bebb-80dc75f61245"          # tax liens with current status
DELINQ = "96e9d6b2-3e1a-4a0c-8ef6-23a049c263d8"         # cumulative delinquent county real estate taxes
MIN_DUE = 10_000
SINCE = "2019-01-01"


def allegheny(http: Http) -> tuple[list[dict], dict]:
    liens = {r["pin"]: r for r in _sql(http, f'''
        SELECT l.pin, count(*) n, sum(l.amount) amt, min(l.filing_date) first_f, max(l.filing_date) last_f,
               string_agg(DISTINCT l.lien_description, '; ') kinds, string_agg(DISTINCT nullif(l.assignee, ''), '; ') assignees
        FROM "{LIENS}" l JOIN "{ALLEGHENY_ASSESS}" a ON a."PARID" = l.pin
        WHERE l.satisfied = false AND l.filing_date >= '{SINCE}' AND a."CLASSDESC" IN ('COMMERCIAL', 'INDUSTRIAL', 'RESIDENTIAL')
        GROUP BY l.pin HAVING sum(l.amount) >= {MIN_DUE // 4}''')}
    delinq = {r["parcel_id"]: r for r in _sql(http, f'''
        SELECT d.parcel_id, count(DISTINCT d.year) yrs, min(d.year) first_yr, max(d.year) last_yr, max(d.asof_date) asof,
               sum(coalesce(d.orig_bill,0) + coalesce(d.penalties,0) + coalesce(d.interest,0) - coalesce(d.total_payments,0)) due
        FROM "{DELINQ}" d JOIN "{ALLEGHENY_ASSESS}" a ON a."PARID" = d.parcel_id
        WHERE a."CLASSDESC" IN ('COMMERCIAL', 'INDUSTRIAL', 'RESIDENTIAL') AND d.year >= '{SINCE[:4]}' GROUP BY d.parcel_id
        HAVING sum(coalesce(d.orig_bill,0) + coalesce(d.penalties,0) + coalesce(d.interest,0) - coalesce(d.total_payments,0)) >= {MIN_DUE // 4}''')}
    pins = sorted(p for p in set(liens) | set(delinq)
                  if (liens.get(p, {}).get("amt") or 0) >= MIN_DUE or (delinq.get(p, {}).get("due") or 0) >= MIN_DUE)
    log.info("PA Allegheny tax: %d liened, %d delinquent parcels; %d with $%s+", len(liens), len(delinq), len(pins), f"{MIN_DUE:,}")
    cols = ", ".join(f'"{c}"' for c in ASSESS_FIELDS)
    parcels = {}
    for i in range(0, len(pins), 300):
        chunk = ",".join("'" + p + "'" for p in pins[i:i + 300])
        for a in _sql(http, f'SELECT {cols} FROM "{ALLEGHENY_ASSESS}" WHERE "PARID" IN ({chunk})'):
            parcels[a["PARID"]] = a
    props = []
    for pin in pins:
        a = parcels.get(pin)
        grp = allegheny_group(a) if a else None
        if not grp or re.search(r"CHURCH|WORSHIP|CEMETER", a.get("USEDESC") or "", re.I):
            continue
        l, d = liens.get(pin) or {}, delinq.get(pin) or {}
        lien_amt, due = max(round(l.get("amt") or 0, 2), 0), max(round(d.get("due") or 0, 2), 0)
        if lien_amt + due < MIN_DUE:
            continue
        parts = []
        if lien_amt:
            kinds = "; ".join(sorted({re.sub(r"\s*Tax Lien$", "", k.strip()) for k in (l.get("kinds") or "").split(";") if k.strip()}))
            parts.append(f"{l['n']} unpaid tax lien{'s' if l['n'] != 1 else ''} filed {str(l['first_f'])[:4]}–{str(l['last_f'])[:4]} "
                         f"({kinds}), ${lien_amt:,.0f}")
        if due:
            parts.append(f"delinquent county taxes for {d['yrs']} year{'s' if d['yrs'] != 1 else ''} "
                         f"({d['first_yr']}–{d['last_yr']}), ${due:,.0f}")
        street = " ".join(x for x in [str(a.get("PROPERTYHOUSENUM") or "").strip(), (a.get("PROPERTYFRACTION") or "").strip(),
                                      (a.get("PROPERTYADDRESS") or "").strip()] if x and x != "0").title()
        mailing = ", ".join(x.strip() for x in [a.get("CHANGENOTICEADDRESS1"), a.get("CHANGENOTICEADDRESS2"),
                                                 a.get("CHANGENOTICEADDRESS3"), a.get("CHANGENOTICEADDRESS4")] if x and x.strip())
        p = {
            "property_id": f"pa:tax:allegheny:{pin}", "state": "PA", "stage": "tsc", "tsc_status": "open", "tsc_kind": "pa_county",
            "category": "target",
            "category_reason": f"Allegheny County class {(a.get('CLASSDESC') or '').title()} · {(a.get('USEDESC') or '').title()}",
            **pa_class_fields(grp, a.get("CLASSDESC"), a.get("USEDESC"), "Allegheny County assessment class / use code"),
            "county": "Allegheny", "muni": re.sub(r"^\d+\w*\s+Ward\s*-\s*", "", (a.get("MUNIDESC") or "").strip()).title(),
            "street": street, "city": (a.get("PROPERTYCITY") or "").strip().title(), "zip": (a.get("PROPERTYZIP") or "").strip(),
            "amount": lien_amt + due, "tax_stage": "; ".join(parts),
            "holder": l.get("assignees") or None, "recorded": str(l.get("last_f") or "")[:10] or None,
            "owner_type": (a.get("OWNERDESC") or "").title() or None, "owner_mailing": re.sub(r"\s+", " ", mailing).title() or None,
            "net_value": a.get("FAIRMARKETTOTAL"), "value_label": "Fair market value (county)",
            "land_val": a.get("FAIRMARKETLAND"), "imprvt_val": a.get("FAIRMARKETBUILDING"),
            "calc_acre": round(a["LOTAREA"] / 43560, 3) if a.get("LOTAREA") else None, "yr_constr": a.get("YEARBLT") or None,
            "bldg_desc": " · ".join(x for x in [(a.get("USEDESC") or "").title(), f"{a['STORIES']} stories" if a.get("STORIES") else "",
                                                f"{int(a['FINISHEDLIVINGAREA']):,} SF" if a.get("FINISHEDLIVINGAREA") else ""] if x),
            "last_sale_price": a.get("SALEPRICE") if (a.get("SALEPRICE") or 0) > 1 else None, "last_sale_date": _mdY(a.get("SALEDATE")),
            "parcel_id": pin, "parcel_url": ALLEGHENY_PARCEL_PAGE + pin, "detail_url": ALLEGHENY_PARCEL_PAGE + pin,
            "tax_note": "Source: Allegheny County Dept. of Court Records tax-lien filings and the Treasurer's delinquent "
                        "real estate taxes (WPRDC open data). Unsatisfied liens filed since 2019.",
            "source": "Allegheny County tax liens + delinquent taxes (WPRDC open data)",
            "latest_status": "Unpaid tax liens",
        }
        props.append({k: v for k, v in p.items() if v not in (None, "")})
    errors: dict = {}
    _outlines(http, props, errors)
    return props, errors


def run() -> dict:
    http = Http(delay=0.2, timeout=240)
    try:
        props, errors = allegheny(http)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"Allegheny tax liens: {e}") from e     # nothing gets closed on a failed read
    return {"properties": props, "seen": len(props), "errors": errors}

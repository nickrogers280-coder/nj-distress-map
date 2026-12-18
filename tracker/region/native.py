"""Each state's own property-classification terms, for the map's class filter.

New Jersey keeps its MOD-IV classes 4A / 4B / 4C. Every other state is filtered by the categories its own
assessors use, never NJ's codes:

  NY  NYS Real Property System class codes: 411 Apartments, 400s Commercial, 500s Recreation &
      Entertainment, 700s Industrial.
  MA  Massachusetts DOR property type codes: 3xx Commercial, 4xx Industrial, 111-112 Apartments,
      0xx Mixed use.
  MD  Maryland SDAT land use codes: C Commercial, CC Commercial Condominium, CR Commercial/Residential,
      RC Residential/Commercial, I Industrial, M Apartments.
  CT  Connecticut assessor (CAMA) use categories, as the town describes the use: Commercial, Mixed Use,
      Industrial, Apartments.
  PA  The county assessment class (Philadelphia OPA categories; Allegheny class; county rolls):
      Commercial, Mixed Use, Industrial, Multi-Family.
  DE  The county's own class: New Castle property class, Kent property use group, Sussex zoning district.
"""
from __future__ import annotations

import re


def _ny(p: dict) -> str:
    code = str(p.get("use_code") or "")[:3]
    if not code.isdigit():
        m = re.search(r"class (\d{3})", p.get("category_reason") or "")
        code = m.group(1) if m else ""
    if not code.isdigit():
        return ""
    n = int(code)
    if n == 411:
        return "411 Apartments"
    if 400 <= n < 500:
        return "400s Commercial"
    if 500 <= n < 600:
        return "500s Recreation & Entertainment"
    if 700 <= n < 800:
        return "700s Industrial"
    return ""


def _ma(p: dict) -> str:
    m = re.match(r"\s*(\d{3})", p.get("class_label") or "")
    if not m:
        return ""
    c = m.group(1)
    if c in ("111", "112"):
        return "111–112 Apartments"
    if c[0] == "0":
        return "0xx Mixed use"
    if c[0] == "3":
        return "3xx Commercial"
    if c[0] == "4":
        return "4xx Industrial"
    return ""


_MD = {"C": "C Commercial", "CC": "CC Commercial Condominium", "CR": "CR Commercial/Residential",
       "RC": "RC Residential/Commercial", "I": "I Industrial", "M": "M Apartments"}


def _md(p: dict) -> str:
    m = re.search(r"land use (\w+)", p.get("category_reason") or "")
    lu = m.group(1) if m else ""
    if (p.get("class_label") or "").startswith("01"):
        return _MD["M"]
    return _MD.get(lu, "")


def _ct(p: dict) -> str:
    if not p.get("pa_group"):
        return ""
    d = (p.get("class_label") or "").lower()
    if re.search(r"mixed|mix use|res style com|apt.*(store|retail)|(store|retail).*apt", d):
        return "Mixed Use"
    return {"Commercial": "Commercial", "Industrial": "Industrial", "Apartments": "Apartments"}[p["pa_group"]]


def _pa(p: dict) -> str:
    if not p.get("pa_group"):
        return ""
    pc = (p.get("prop_class") or "").strip().lower()
    label = (p.get("class_label") or "").lower()
    if "mixed" in pc or re.search(r"apt'?s over|apartments over|str/apt|store w/ ?dwell|w/off|b/off", label):
        return "Mixed Use"
    if p["pa_group"] == "Apartments" or re.search(r"apart|multi", pc):
        return "Multi-Family (5+ units)"
    if p["pa_group"] == "Industrial":
        return "Industrial"
    return "Commercial"


def _de(p: dict) -> str:
    if not p.get("pa_group"):
        return ""
    sysname = p.get("class_system") or ""
    if sysname.startswith("Sussex"):
        return "Sussex: zoned industrial (LI/HI)" if p["pa_group"] == "Industrial" else "Sussex: zoned commercial (C/B/CR)"
    if sysname.startswith("Kent"):
        return f"Kent: {p['pa_group'].lower()} use"
    return {"Commercial": "New Castle: Commercial", "Industrial": "New Castle: Industrial",
            "Apartments": "New Castle: Apartment"}[p["pa_group"]]


RULES = {"NY": _ny, "MA": _ma, "MD": _md, "CT": _ct, "PA": _pa, "DE": _de}


def native_class(state: str, p: dict) -> str:
    """The filter category in this state's own terms; '' = needs review (no confirmed class)."""
    if p.get("category") != "target":
        return ""
    fn = RULES.get(state.upper())
    return fn(p) if fn else ""

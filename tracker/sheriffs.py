"""Sheriff sale lists for the counties that don't publish on CivilView.

Each county's own sheriff site is read into the same ListingRow / SaleDetail shapes the
CivilView reader produces, so the pipeline treats every county alike. These sites only
show the open sale list (no sold/cancelled history), so REO outcomes for them come from
state deed records (reo_history) rather than the sheriff.

County IDs here are our own (CivilView has none for these sites) and sit above 100 so they
never collide with CivilView's.
"""
from __future__ import annotations

import hashlib
import logging
import re

from .civilview import CivilViewClient, ListingRow, SaleDetail

log = logging.getLogger(__name__)

OWN_SITES = {
    101: "Mercer",
    102: "Ocean",
    103: "Somerset",
    104: "Sussex",
    105: "Warren",
}


def synthetic_id(cid: int, *parts: str) -> str:
    """Stable row id for sites without their own listing ids."""
    h = hashlib.sha1("|".join(p or "" for p in parts).encode()).hexdigest()[:12]
    return f"{cid}-{h}"


class SheriffRouter:
    """CivilView for CivilView counties, the county's own site for the rest."""

    def __init__(self, cv: CivilViewClient, readers: dict | None = None):
        self.cv = cv
        self.readers = readers if readers is not None else default_readers(cv)
        self._details: dict[str, SaleDetail] = {}

    def _reader(self, cid: int):
        return self.readers.get(cid)

    def list_open(self, cid: int) -> list[ListingRow]:
        r = self._reader(cid)
        if r is None:
            return self.cv.list_open(cid)
        pairs = r.fetch()
        for row, det in pairs:
            self._details[row.property_id] = det
        return [row for row, _ in pairs]

    def list_sold(self, cid: int) -> list[ListingRow]:
        if self._reader(cid) is not None:
            return []
        return self.cv.list_sold(cid)

    def detail(self, property_id: str) -> SaleDetail:
        pid = str(property_id)
        if pid in self._details:
            return self._details[pid]
        if re.match(r"^1\d\d-", pid):
            raise LookupError("own-site listing is no longer on the county's list")
        return self.cv.detail(pid)

    @staticmethod
    def listing_url(rec: dict) -> str:
        r = READER_URLS.get(rec.get("county_id"))
        if r:
            return rec.get("source_url") or r
        return CivilViewClient.listing_url(rec)


READER_URLS: dict[int, str] = {}


def default_readers(cv: CivilViewClient) -> dict:
    return {}

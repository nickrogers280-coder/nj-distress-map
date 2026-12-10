"""Contact lookups for clerk systems other than Sunrise PRESS.

enrich_one() wants a client with search_name(), open_document() and page_image() (the PressClient shape).
AdapterClient gives any clerk reader that has name_rows() and pages() that shape: a name search returns
index rows, and opening a document reads its page images through the reader's own viewer."""
from __future__ import annotations

import logging
import re

from .press import IndexRow

log = logging.getLogger(__name__)


def _mdy(iso: str | None) -> str:
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", iso or "")
    return f"{int(m.group(2))}/{int(m.group(3))}/{m.group(1)}" if m else (iso or "")


class AdapterClient:
    def __init__(self, adapter):
        self.ad = adapter
        self.base = getattr(adapter, "base", "") or getattr(adapter, "ROOT", "")
        self.last_error = None
        self.debug_png = self.debug_html = None
        self.direct_pages: list[bytes] = []
        self._meta: dict[str, dict] = {}

    def search_name(self, name: str) -> list[IndexRow]:
        rows = []
        for r in self.ad.name_rows(name):
            self._meta.setdefault(r["instrument"], r)
            rows.append(IndexRow(doc_type=r.get("doc_type") or "", direct=r.get("direct") or "",
                                 indirect=r.get("indirect") or "", instrument=r["instrument"],
                                 recorded=_mdy(r.get("recorded")), town=r.get("town") or "",
                                 block=r.get("block") or "", lot=r.get("lot") or "", view=""))
        return rows

    def open_document(self, instrument: str):
        self.last_error, self.direct_pages = None, []
        g = dict(self._meta.get(instrument) or {"instrument": instrument})
        g.setdefault("defendants", []); g.setdefault("plaintiffs", [])
        pngs = self.ad.pages(g, 6)
        if not pngs:
            self.last_error = getattr(self.ad, "last_error", None) or "no page images"
            return None
        self.direct_pages = pngs
        return "direct", len(pngs)

    def page_image(self, tile: str, index: int) -> bytes | None:
        return self.direct_pages[index] if 0 <= index < len(self.direct_pages) else None

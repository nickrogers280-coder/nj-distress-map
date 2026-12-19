"""Storage, change detection and map export for the out-of-state trackers (data/region.db)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .native import native_class

SCHEMA = """
CREATE TABLE IF NOT EXISTS props (
    property_id TEXT PRIMARY KEY,
    state       TEXT,
    source      TEXT,
    category    TEXT,
    is_open     INTEGER,
    first_seen  TEXT,
    last_seen   TEXT,
    closed_at   TEXT,
    data        TEXT
);
CREATE INDEX IF NOT EXISTS ix_props_state ON props(state, is_open);
CREATE TABLE IF NOT EXISTS alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    property_id TEXT,
    state       TEXT,
    ts          TEXT,
    kind        TEXT,
    old_value   TEXT,
    new_value   TEXT,
    notified    INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS runs (
    state TEXT, source TEXT, at TEXT, seen INTEGER, tracked INTEGER, errors TEXT
);
"""

WATCH = {"sale_date": "sale_date", "latest_status": "status", "judgment": "judgment", "upset": "upset"}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class RegionDB:
    def __init__(self, path: Path | str):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def _alert(self, pid, state, ts, kind, old=None, new=None, notified=0):
        self.conn.execute("INSERT INTO alerts(property_id,state,ts,kind,old_value,new_value,notified) VALUES (?,?,?,?,?,?,?)",
                          (pid, state, ts, kind, None if old is None else str(old), None if new is None else str(new), notified))

    def merge(self, state: str, source: str, props: list[dict], ts: str, complete: bool, skip_counties=()) -> dict:
        """Upsert this source's current listings; close the ones that dropped off (when the read was complete)."""
        baseline = not self.conn.execute("SELECT 1 FROM props WHERE source=? LIMIT 1", (source,)).fetchone()
        stats = {"new": 0, "changed": 0, "closed": 0, "tracked": len(props), "baseline": baseline}
        seen = set()
        for p in props:
            pid = p["property_id"]
            seen.add(pid)
            row = self.conn.execute("SELECT * FROM props WHERE property_id=?", (pid,)).fetchone()
            if row is None:
                p = {**p, "first_seen": ts}
                self.conn.execute("INSERT INTO props VALUES (?,?,?,?,?,?,?,?,?)",
                                  (pid, state, source, p["category"], 1, ts, ts, None, json.dumps(p)))
                # A source's first read goes on the timeline but isn't emailed (it's the starting list, not news).
                self._alert(pid, state, ts, "new", notified=1 if baseline else 0)
                stats["new"] += 1
                continue
            old = json.loads(row["data"])
            for field, kind in WATCH.items():
                a, b = old.get(field), p.get(field)
                if b not in (None, "") and a not in (None, "") and str(a) != str(b):
                    if kind in ("judgment", "upset") and abs(float(a) - float(b)) < 1:
                        continue
                    self._alert(pid, state, ts, kind, a, b)
                    stats["changed"] += 1
            if not row["is_open"]:
                self._alert(pid, state, ts, "relisted", None, p.get("latest_status"))
            # Keep history the source no longer shows.
            hist = [list(h) for h in old.get("status_history") or []]
            for h in p.get("status_history") or []:
                if list(h) not in hist:
                    hist.append(list(h))
            hist.sort(key=lambda h: h[1] or "9999")
            merged = {**old, **{k: v for k, v in p.items() if v not in (None, "", [])}, "status_history": hist,
                      "first_seen": row["first_seen"]}
            self.conn.execute("UPDATE props SET category=?, is_open=1, last_seen=?, closed_at=NULL, data=? WHERE property_id=?",
                              (p["category"], ts, json.dumps(merged), pid))
        if complete and props:
            for row in self.conn.execute("SELECT property_id, data FROM props WHERE source=? AND is_open=1", (source,)).fetchall():
                if row["property_id"] in seen:
                    continue
                d = json.loads(row["data"])
                # A county whose read failed this run keeps its listings open (an outage isn't a sale ending).
                if any((d.get("county") or "").lower() == c.lower() for c in skip_counties):
                    continue
                self.conn.execute("UPDATE props SET is_open=0, closed_at=? WHERE property_id=?", (ts, row["property_id"]))
                self._alert(row["property_id"], state, ts, "closed", d.get("latest_status"), "Off the sale list")
                stats["closed"] += 1
        self.conn.commit()
        return stats

    def log_run(self, state, source, ts, seen, tracked, errors):
        self.conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?)", (state, source, ts, seen, tracked, json.dumps(errors)[:4000]))
        self.conn.commit()

    def pending_alerts(self) -> list[dict]:
        rows = self.conn.execute("""SELECT a.*, p.data FROM alerts a JOIN props p USING(property_id)
                                    WHERE a.notified=0 ORDER BY a.state, a.ts""").fetchall()
        return [{**dict(r), "prop": json.loads(r["data"])} for r in rows]

    def mark_notified(self, ids: list[int]) -> None:
        self.conn.executemany("UPDATE alerts SET notified=1 WHERE id=?", [(i,) for i in ids])
        self.conn.commit()

    def export(self, state: str, out: Path, closed_days: int = 60) -> dict:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=closed_days)).isoformat()
        rows = self.conn.execute("SELECT * FROM props WHERE state=? AND (is_open=1 OR closed_at>=?)", (state, cutoff)).fetchall()
        props = []
        for r in rows:
            d = json.loads(r["data"])
            d.update({"is_open": r["is_open"], "closed_at": r["closed_at"], "first_seen": r["first_seen"],
                      "category": r["category"]})
            if not r["is_open"]:
                d["outcome_status"] = d.get("latest_status")
            if d.get("stage") in ("reo_hist", "sale_hist"):
                d["is_open"] = 0          # a recorded deed: on the map as bank-owned / sold, never an open auction
            d["native_class"] = native_class(state, d)
            if state.upper() == "NY" and d.get("prop_class") in ("4A", "4B", "4C"):
                d["prop_class"] = d["native_class"] or None      # never NJ's codes outside NJ
                d["class_label"] = d["native_class"] or d.get("class_label")
            props.append(d)
        pre = {p["property_id"] for p in props if p.get("stage") == "pre"}
        alerts = [dict(a) for a in self.conn.execute(
            "SELECT id, property_id, ts, kind, old_value, new_value FROM alerts WHERE state=? ORDER BY ts DESC, id DESC LIMIT 3000",
            (state,)).fetchall()]
        for a in alerts:
            if a["kind"] == "new" and a["property_id"] in pre:
                a["kind"] = "lis_pendens"     # a court filing, not a sheriff-sale listing
        runs = self.conn.execute("SELECT * FROM runs WHERE state=? ORDER BY at DESC LIMIT 20", (state,)).fetchall()
        last = {}
        for r in runs:
            last.setdefault(r["source"], {"at": r["at"], "seen": r["seen"], "tracked": r["tracked"],
                                          "errors": json.loads(r["errors"] or "{}")})
        data = {"generated_at": now_iso(), "state": state, "sources": last,
                "last_run": {"at": max((v["at"] for v in last.values()), default=None),
                             "county_errors": {k: v for src in last.values() for k, v in (src["errors"] or {}).items()},
                             "counties": {}},
                "properties": props, "alerts": alerts}
        counts: dict[str, int] = {}
        for p in props:
            if p["is_open"]:
                counts[p.get("county") or "?"] = counts.get(p.get("county") or "?", 0) + 1
        data["last_run"]["counties"] = counts
        out.write_text(json.dumps(data, separators=(",", ":")))
        return {"properties": len(props), "alerts": len(alerts)}

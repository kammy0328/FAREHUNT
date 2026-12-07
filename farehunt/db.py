"""SQLite price history, alert log and run log."""
from __future__ import annotations

import json
import sqlite3
import threading
import os
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id TEXT NOT NULL,
    key TEXT NOT NULL,          -- e.g. "2027-02-07|2027-02-11" or "flex"
    source TEXT NOT NULL,       -- google / skyscanner / naver / best
    price REAL NOT NULL,
    ts REAL NOT NULL,
    depart TEXT, ret TEXT,
    url TEXT, detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_obs ON observations(watch_id, key, source, ts);

CREATE TABLE IF NOT EXISTS calendar (
    watch_id TEXT NOT NULL,
    direction TEXT NOT NULL,    -- out / back
    date TEXT NOT NULL,
    price REAL NOT NULL,
    ts REAL NOT NULL,
    url TEXT,
    PRIMARY KEY (watch_id, direction, date)
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id TEXT NOT NULL,
    key TEXT NOT NULL,
    tier TEXT NOT NULL,         -- deal / mega / sale
    price REAL,
    ts REAL NOT NULL,
    title TEXT, message TEXT, url TEXT
);

CREATE TABLE IF NOT EXISTS sale_seen (
    page_url TEXT NOT NULL,
    line_hash TEXT NOT NULL,
    first_seen REAL NOT NULL,
    PRIMARY KEY (page_url, line_hash)
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    watch_id TEXT, ts REAL NOT NULL, level TEXT, message TEXT
);
CREATE TABLE IF NOT EXISTS source_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT, ts REAL NOT NULL, ok INTEGER, message TEXT
);
CREATE INDEX IF NOT EXISTS ix_source_events ON source_events(source, ts);
CREATE TABLE IF NOT EXISTS sale_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, airline TEXT, ts REAL, source TEXT, text TEXT
);
CREATE TABLE IF NOT EXISTS flight_prices (
    watch_id TEXT, key TEXT, flight TEXT, price REAL, ts REAL
);
CREATE INDEX IF NOT EXISTS ix_fp ON flight_prices(watch_id, key, flight, ts);
CREATE TABLE IF NOT EXISTS alert_meta (
    alert_id INTEGER PRIMARY KEY, watch_id TEXT, airline TEXT, hour INTEGER, tier TEXT,
    vote INTEGER, vote_ts REAL
);
"""

DAY = 86400


class DB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    def _exec(self, sql, args=()):
        with self._lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def _all(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    # ---------- observations ----------
    def add_obs(self, watch_id, key, source, price, depart=None, ret=None, url=None, detail=None, ts=None):
        self._exec(
            "INSERT INTO observations(watch_id,key,source,price,ts,depart,ret,url,detail) VALUES (?,?,?,?,?,?,?,?,?)",
            (watch_id, key, source, float(price), ts or time.time(), depart, ret, url,
             json.dumps(detail, ensure_ascii=False) if detail is not None else None),
        )

    def history(self, watch_id, key, source="best", days=30, before=None):
        before = before or time.time()
        return self._all(
            "SELECT price, ts FROM observations WHERE watch_id=? AND key=? AND source=? AND ts>=? AND ts<? ORDER BY ts",
            (watch_id, key, source, before - days * DAY, before),
        )

    def obs_with_depart(self, watch_id, source="best", days=180):
        return self._all(
            "SELECT price, ts, depart, key FROM observations WHERE watch_id=? AND source=? AND ts>=? ORDER BY ts",
            (watch_id, source, time.time() - days * DAY),
        )

    def curve_rows(self, days=365):
        """Daily-ish best prices of every watch with their departure dates (for the rise-before-departure curve)."""
        return self._all(
            "SELECT watch_id, key, depart, MIN(price) AS price, MIN(ts) AS ts FROM observations "
            "WHERE source='best' AND depart IS NOT NULL AND ts>=? "
            "GROUP BY watch_id, key, depart, CAST(ts / 86400 AS INTEGER)", (time.time() - days * DAY,))

    # ---------- per-flight prices (fare buckets) ----------
    def add_flight_prices(self, watch_id, key, rows, ts=None):
        ts = ts or time.time()
        with self._lock:
            self.conn.executemany("INSERT INTO flight_prices(watch_id,key,flight,price,ts) VALUES (?,?,?,?,?)",
                                  [(watch_id, key, f, float(p), ts) for f, p in rows])
            self.conn.commit()

    def flight_series(self, watch_id, key, flight, days=21):
        return [(r["ts"], r["price"]) for r in self._all(
            "SELECT ts, price FROM flight_prices WHERE watch_id=? AND key=? AND flight=? AND ts>=? ORDER BY ts",
            (watch_id, key, flight, time.time() - days * DAY))]

    def all_time_min(self, watch_id, key, source="best", before=None):
        before = before or time.time()
        r = self._all(
            "SELECT MIN(price) AS m FROM observations WHERE watch_id=? AND key=? AND source=? AND ts<?",
            (watch_id, key, source, before),
        )
        return r[0]["m"] if r and r[0]["m"] is not None else None

    def latest(self, watch_id, limit=20):
        return self._all(
            "SELECT * FROM observations WHERE watch_id=? ORDER BY ts DESC LIMIT ?", (watch_id, limit)
        )

    def latest_best_key(self, watch_id, key, source="best"):
        r = self._all("SELECT * FROM observations WHERE watch_id=? AND key=? AND source=? ORDER BY ts DESC LIMIT 1",
                      (watch_id, key, source))
        return r[0] if r else None

    def latest_best(self, watch_id, source="best"):
        r = self._all(
            "SELECT * FROM observations WHERE watch_id=? AND source=? ORDER BY ts DESC LIMIT 1", (watch_id, source)
        )
        return r[0] if r else None

    # ---------- calendar ----------
    def upsert_calendar(self, watch_id, direction, date, price, url=None):
        self._exec(
            "INSERT INTO calendar(watch_id,direction,date,price,ts,url) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(watch_id,direction,date) DO UPDATE SET price=excluded.price, ts=excluded.ts, url=excluded.url",
            (watch_id, direction, date, float(price), time.time(), url),
        )

    def calendar(self, watch_id, direction):
        rows = self._all("SELECT date, price, url, ts FROM calendar WHERE watch_id=? AND direction=?", (watch_id, direction))
        return {r["date"]: r for r in rows}

    def clear_calendar(self, watch_id):
        self._exec("DELETE FROM calendar WHERE watch_id=?", (watch_id,))

    # ---------- alerts ----------
    def add_alert(self, watch_id, key, tier, price, title, message, url):
        cur = self._exec(
            "INSERT INTO alerts(watch_id,key,tier,price,ts,title,message,url) VALUES (?,?,?,?,?,?,?,?)",
            (watch_id, key, tier, price, time.time(), title, message, url),
        )
        return cur.lastrowid

    # ---------- alert feedback (👍/👎 in Telegram) ----------
    def add_alert_meta(self, alert_id, watch_id, airline, hour, tier):
        self._exec("INSERT OR REPLACE INTO alert_meta(alert_id, watch_id, airline, hour, tier) VALUES (?,?,?,?,?)",
                   (alert_id, watch_id, airline, hour, tier))

    def set_vote(self, alert_id, vote):
        self._exec("UPDATE alert_meta SET vote=?, vote_ts=? WHERE alert_id=?", (vote, time.time(), alert_id))

    def votes(self, watch_id=None):
        if watch_id:
            return self._all("SELECT * FROM alert_meta WHERE vote IS NOT NULL AND watch_id=?", (watch_id,))
        return self._all("SELECT * FROM alert_meta WHERE vote IS NOT NULL")

    def clear_votes(self, watch_id, field, value):
        if field not in ("airline", "hour"):
            return
        self._exec(f"UPDATE alert_meta SET vote=NULL WHERE watch_id=? AND {field}=?", (watch_id, value))

    def alerts_of(self, watch_id):
        return self._all("SELECT id, title FROM alerts WHERE watch_id=?", (watch_id,))

    def delete_alert(self, alert_id):
        self._exec("DELETE FROM alerts WHERE id=?", (alert_id,))

    def count_alerts(self, watch_id, days=30, tiers=("deal", "mega")):
        q = ",".join("?" * len(tiers))
        r = self._all(f"SELECT COUNT(*) n FROM alerts WHERE watch_id=? AND ts>=? AND tier IN ({q})",
                      (watch_id, time.time() - days * DAY, *tiers))
        return r[0]["n"] if r else 0

    def first_obs_ts(self, watch_id):
        r = self._all("SELECT MIN(ts) t FROM observations WHERE watch_id=?", (watch_id,))
        return r[0]["t"] if r else None

    def last_alert(self, watch_id, key):
        r = self._all("SELECT * FROM alerts WHERE watch_id=? AND key=? ORDER BY ts DESC LIMIT 1", (watch_id, key))
        return r[0] if r else None

    def recent_alerts(self, limit=200):
        return self._all("SELECT * FROM alerts ORDER BY ts DESC LIMIT ?", (limit,))

    # ---------- sale pages ----------
    def sale_known(self, page_url) -> set[str]:
        return {r["line_hash"] for r in self._all("SELECT line_hash FROM sale_seen WHERE page_url=?", (page_url,))}

    def sale_mark(self, page_url, hashes):
        now = time.time()
        with self._lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO sale_seen(page_url,line_hash,first_seen) VALUES (?,?,?)",
                [(page_url, h, now) for h in hashes],
            )
            self.conn.commit()

    # ---------- run log ----------
    def log(self, watch_id, level, message):
        self._exec("INSERT INTO runs(watch_id,ts,level,message) VALUES (?,?,?,?)", (watch_id, time.time(), level, message))

    def verdict_rows(self, days=90):
        import json as _json
        rows = self._all("SELECT watch_id, key, price, ts, detail FROM observations WHERE source='best' AND ts>=? ORDER BY ts",
                         (time.time() - days * DAY,))
        for r in rows:
            try:
                r["detail"] = _json.loads(r["detail"]) if r["detail"] else {}
            except (ValueError, TypeError):
                r["detail"] = {}
        return rows

    def add_sale_event(self, airline, source, text):
        # one per airline per day is enough
        day0 = time.time() // DAY * DAY
        if self._all("SELECT 1 FROM sale_events WHERE airline=? AND ts>=?", (airline, day0)):
            return
        self._exec("INSERT INTO sale_events(airline, ts, source, text) VALUES (?,?,?,?)",
                   (airline, time.time(), source, (text or "")[:200]))

    def sale_events(self, days=800) -> dict:
        out: dict = {}
        for r in self._all("SELECT airline, ts FROM sale_events WHERE ts>=? ORDER BY ts", (time.time() - days * DAY,)):
            out.setdefault(r["airline"], []).append(r["ts"])
        return out

    def drop_rows(self, days=90):
        return self._all("SELECT watch_id, key, source, price, ts FROM observations WHERE source IN ('best','patrol') "
                         "AND ts>=? ORDER BY watch_id, key, source, ts", (time.time() - days * DAY,))

    def compact(self, days=90) -> int:
        """Keep the history small: observations older than `days` are reduced to the cheapest one per
        watch / date pair / site / day (charts, record lows and verdicts only use daily lows), old work
        logs are dropped, and the file is vacuumed when a lot was removed. Returns rows removed."""
        cut = time.time() - days * DAY
        before = self._all("SELECT COUNT(*) n FROM observations")[0]["n"]
        self._exec("""
            DELETE FROM observations WHERE ts < ? AND id NOT IN (
                SELECT id FROM (
                    SELECT id, ROW_NUMBER() OVER (
                        PARTITION BY watch_id, key, source, CAST(ts / 86400 AS INTEGER) ORDER BY price, ts) rn
                    FROM observations WHERE ts < ?) WHERE rn = 1)""", (cut, cut))
        removed = before - self._all("SELECT COUNT(*) n FROM observations")[0]["n"]
        self._exec("DELETE FROM runs WHERE ts < ?", (cut,))
        self._exec("DELETE FROM flight_prices WHERE ts < ?", (time.time() - 45 * DAY,))
        self._exec("DELETE FROM source_events WHERE ts < ?", (time.time() - 60 * DAY,))
        if removed > 5000:
            with self._lock:
                self.conn.execute("VACUUM")
        return removed

    def size_mb(self) -> float:
        try:
            return os.path.getsize(self.path) / 1048576
        except (OSError, AttributeError):
            return 0.0

    def add_source_event(self, source, ok, message=""):
        self._exec("INSERT INTO source_events(source, ts, ok, message) VALUES (?,?,?,?)",
                   (source, time.time(), 1 if ok else 0, (message or "")[:300]))

    def source_stats(self, days=7):
        """{source: {'ok','fail','last_ok','last_err','last_err_ts'}} for the status page."""
        since = time.time() - days * DAY
        out = {}
        for r in self._all("SELECT source, ok, COUNT(*) n, MAX(ts) t FROM source_events WHERE ts>=? GROUP BY source, ok", (since,)):
            d = out.setdefault(r["source"], {"ok": 0, "fail": 0, "last_ok": None, "last_err": None, "last_err_ts": None})
            if r["ok"]:
                d["ok"], d["last_ok"] = r["n"], r["t"]
            else:
                d["fail"] = r["n"]
        for src, d in out.items():
            e = self._all("SELECT ts, message FROM source_events WHERE source=? AND ok=0 ORDER BY ts DESC LIMIT 1", (src,))
            if e:
                d["last_err"], d["last_err_ts"] = e[0]["message"], e[0]["ts"]
        self._exec("DELETE FROM source_events WHERE ts < ?", (time.time() - 60 * DAY,))
        return out

    def recent_logs(self, limit=300):
        return self._all("SELECT * FROM runs ORDER BY ts DESC LIMIT ?", (limit,))

    def last_run(self, watch_id):
        r = self._all("SELECT ts FROM runs WHERE watch_id=? AND level IN ('ok','error') ORDER BY ts DESC LIMIT 1", (watch_id,))
        return r[0]["ts"] if r else None

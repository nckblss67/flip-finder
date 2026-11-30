"""SQLite storage: seen listings, decisions, comps, alerts, caches, spend, settings."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS listings (
    source TEXT NOT NULL,
    id TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    title TEXT,
    price REAL,
    url TEXT,
    location TEXT,
    decision TEXT,          -- alerted / held / rejected / error
    reason TEXT,
    data TEXT,              -- full listing JSON
    PRIMARY KEY (source, id)
);
CREATE TABLE IF NOT EXISTS comps (           -- every working machine seen (used from stage 3)
    source TEXT, id TEXT, seen_at TEXT,
    type TEXT, brand TEXT, tier TEXT, capacity_kg REAL, age_years REAL,
    asking_price REAL, area TEXT,
    PRIMARY KEY (source, id)
);
CREATE TABLE IF NOT EXISTS alerts (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT, listing_id TEXT, created_at TEXT,
    title TEXT, price REAL, profit REAL,
    status TEXT,            -- sent / held / dry_run
    text TEXT,
    bought_price REAL, bought_at TEXT,
    sold_price REAL, sold_at TEXT
);
CREATE TABLE IF NOT EXISTS geocache (query TEXT PRIMARY KEY, lat REAL, lon REAL, place TEXT);
CREATE TABLE IF NOT EXISTS routecache (key TEXT PRIMARY KEY, miles REAL, minutes REAL);
CREATE TABLE IF NOT EXISTS spend (at TEXT, month TEXT, what TEXT, gbp REAL);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def _one(self, sql: str, args: tuple = ()):
        with self.lock:
            return self.conn.execute(sql, args).fetchone()

    def _all(self, sql: str, args: tuple = ()):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    # ---- listings / dedupe ----
    def seen(self, source: str, lid: str) -> bool:
        return self._one("SELECT 1 FROM listings WHERE source=? AND id=?", (source, lid)) is not None

    def record_listing(self, listing, decision: str, reason: str = "") -> None:
        self._exec(
            "INSERT OR REPLACE INTO listings (source,id,first_seen,title,price,url,location,decision,reason,data)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (listing.source, listing.id, now_utc().isoformat(), listing.title, listing.price,
             listing.url, listing.location, decision, reason, json.dumps(listing.to_dict())),
        )

    def recent_decisions(self, limit: int = 50):
        return self._all(
            "SELECT source,id,first_seen,title,price,decision,reason FROM listings ORDER BY first_seen DESC LIMIT ?",
            (limit,),
        )

    # ---- comps ----
    def add_comp(self, listing, vetting, tier: str) -> None:
        self._exec(
            "INSERT OR REPLACE INTO comps VALUES (?,?,?,?,?,?,?,?,?,?)",
            (listing.source, listing.id, now_utc().isoformat(), vetting.type, vetting.brand, tier,
             vetting.capacity_kg, vetting.approx_age_years, listing.price, listing.location),
        )

    # ---- alerts ----
    def add_alert(self, deal, status: str, text: str) -> int:
        cur = self._exec(
            "INSERT INTO alerts (source,listing_id,created_at,title,price,profit,status,text) VALUES (?,?,?,?,?,?,?,?)",
            (deal.listing.source, deal.listing.id, now_utc().isoformat(), deal.listing.title,
             deal.listing.price, deal.profit, status, text),
        )
        return int(cur.lastrowid)

    def set_alert_text(self, alert_id: int, text: str) -> None:
        self._exec("UPDATE alerts SET text=? WHERE alert_id=?", (text, alert_id))

    def recent_alerts(self, hours: float = 24):
        since = (now_utc() - timedelta(hours=hours)).isoformat()
        return self._all("SELECT * FROM alerts WHERE created_at >= ?", (since,))

    def held_alerts(self):
        return self._all("SELECT * FROM alerts WHERE status='held' ORDER BY alert_id")

    def set_alert_status(self, alert_id: int, status: str) -> None:
        self._exec("UPDATE alerts SET status=? WHERE alert_id=?", (status, alert_id))

    def get_alert(self, alert_id: int):
        return self._one("SELECT * FROM alerts WHERE alert_id=?", (alert_id,))

    def mark_bought(self, alert_id: int, price: float) -> bool:
        cur = self._exec(
            "UPDATE alerts SET bought_price=?, bought_at=? WHERE alert_id=?",
            (price, now_utc().isoformat(), alert_id),
        )
        return cur.rowcount > 0

    # ---- caches ----
    def geocache_get(self, q: str):
        return self._one("SELECT lat,lon,place FROM geocache WHERE query=?", (q,))

    def geocache_put(self, q: str, lat, lon, place: str) -> None:
        self._exec("INSERT OR REPLACE INTO geocache VALUES (?,?,?,?)", (q, lat, lon, place))

    def routecache_get(self, key: str):
        return self._one("SELECT miles,minutes FROM routecache WHERE key=?", (key,))

    def routecache_put(self, key: str, miles: float, minutes: float) -> None:
        self._exec("INSERT OR REPLACE INTO routecache VALUES (?,?,?)", (key, miles, minutes))

    # ---- spend ----
    def add_spend(self, what: str, gbp: float) -> None:
        n = now_utc()
        self._exec("INSERT INTO spend VALUES (?,?,?,?)", (n.isoformat(), n.strftime("%Y-%m"), what, gbp))

    def month_spend(self) -> float:
        row = self._one("SELECT COALESCE(SUM(gbp),0) AS s FROM spend WHERE month=?", (now_utc().strftime("%Y-%m"),))
        return float(row["s"])

    def month_spend_by(self):
        return self._all(
            "SELECT what, ROUND(SUM(gbp),2) AS gbp, COUNT(*) AS n FROM spend WHERE month=? GROUP BY what",
            (now_utc().strftime("%Y-%m"),),
        )

    # ---- settings set from Telegram ----
    def kv_get(self, k: str, default=None):
        row = self._one("SELECT v FROM kv WHERE k=?", (k,))
        return json.loads(row["v"]) if row else default

    def kv_set(self, k: str, v) -> None:
        self._exec("INSERT OR REPLACE INTO kv VALUES (?,?)", (k, json.dumps(v)))

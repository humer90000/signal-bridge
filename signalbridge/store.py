# sqlite. whatever has to survive a restart goes here
from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals(
  key TEXT PRIMARY KEY, received REAL, source TEXT, symbol TEXT, action TEXT, kind TEXT,
  class TEXT, timeframe INTEGER, bar_time REAL, price REAL, sl REAL, used TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS orders(
  id TEXT PRIMARY KEY, grp TEXT, account TEXT, type TEXT, symbol TEXT, side TEXT,
  volume REAL, sl REAL, tp REAL, ref_price REAL, spread REAL, target_r REAL, risk_money REAL,
  margin REAL, ticket INTEGER DEFAULT 0, status TEXT, created REAL, expires REAL,
  fill_price REAL, slippage REAL, retcode INTEGER, message TEXT DEFAULT '', updated REAL);
CREATE INDEX IF NOT EXISTS orders_open ON orders(account, status);
CREATE TABLE IF NOT EXISTS deals(
  account TEXT, deal INTEGER, ticket INTEGER, symbol TEXT, volume REAL, price REAL,
  profit REAL, commission REAL, swap REAL, time REAL, PRIMARY KEY(account, deal));
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL, level TEXT, account TEXT, type TEXT, data TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""


class Store:
    def __init__(self, path: str):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(SCHEMA)

    @contextmanager
    def tx(self) -> Iterator[None]:
        with self.lock:
            if self.db.in_transaction:
                yield
                return
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                # a failed commit can leave the transaction open, and then nothing is ever saved again.
                # sqlite may also have rolled back by itself, hence the check
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def run(self, sql: str, *args: Any) -> int:
        with self.lock:
            return self.db.execute(sql, args).rowcount

    def all(self, sql: str, *args: Any) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def one(self, sql: str, *args: Any) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def get(self, key: str, default: Any = None) -> Any:
        row = self.one("SELECT v FROM kv WHERE k=?", key)
        return json.loads(row["v"]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.run("INSERT INTO kv VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                 key, json.dumps(value))

    def close(self) -> None:
        with self.lock:
            self.db.close()

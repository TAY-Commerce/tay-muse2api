"""SQLite store. One process owns it (see service.single_instance), one lock serialises writes."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id TEXT PRIMARY KEY, provider TEXT NOT NULL, label TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}',
  secret BLOB, secret_tail TEXT, secret_env TEXT, enabled INTEGER NOT NULL DEFAULT 1,
  priority INTEGER NOT NULL DEFAULT 10, max_concurrency INTEGER NOT NULL DEFAULT 1,
  monthly_limit INTEGER NOT NULL DEFAULT 0, paused TEXT, last_check REAL, last_status TEXT, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, key_id TEXT NOT NULL, parent_id TEXT, kind TEXT NOT NULL, provider TEXT NOT NULL,
  account_id TEXT, params TEXT NOT NULL, status TEXT NOT NULL, upstream_id TEXT, media TEXT, output TEXT,
  result TEXT, error_code TEXT, error TEXT, tried TEXT NOT NULL DEFAULT '[]', attempts INTEGER NOT NULL DEFAULT 0,
  not_before REAL NOT NULL DEFAULT 0, idem TEXT, idem_hash TEXT, created REAL NOT NULL, started REAL, finished REAL);
CREATE UNIQUE INDEX IF NOT EXISTS jobs_idem ON jobs(key_id, idem) WHERE idem IS NOT NULL;
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status, created);
CREATE INDEX IF NOT EXISTS jobs_key ON jobs(key_id, created);
"""


class DB:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.executescript(SCHEMA)

    def all(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.con.execute(sql, args).fetchall()]

    def one(self, sql: str, *args) -> dict | None:
        rows = self.all(sql, *args)
        return rows[0] if rows else None

    def run(self, sql: str, *args) -> int:
        with self.lock:
            return self.con.execute(sql, args).rowcount

    def insert(self, table: str, row: dict) -> None:
        cols = ",".join(row)
        self.run(f"INSERT INTO {table}({cols}) VALUES({','.join('?' * len(row))})", *map(_plain, row.values()))

    def update(self, table: str, row_id: str, **fields) -> None:
        if fields:
            self.run(f"UPDATE {table} SET {','.join(f'{k}=?' for k in fields)} WHERE id=?",
                     *map(_plain, fields.values()), row_id)

    def backup(self, path: Path) -> None:
        with self.lock:
            dest = sqlite3.connect(path)
            self.con.backup(dest)
            dest.close()

    def close(self) -> None:
        with self.lock:
            self.con.close()


def _plain(v):
    return json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v

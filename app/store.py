"""SQLite persistence. One connection per thread; every apply runs in a
BEGIN IMMEDIATE transaction, so concurrent writers serialize instead of
racing. On Postgres the equivalent is a transaction with
SELECT ... FOR UPDATE on the pa_state row."""
from __future__ import annotations

import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    pa_id TEXT NOT NULL,
    channel TEXT NOT NULL,
    source_event_id TEXT NOT NULL,
    status TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    confidence REAL NOT NULL,
    ambiguous_fields TEXT NOT NULL DEFAULT '',
    outcome TEXT NOT NULL,
    UNIQUE (channel, source_event_id)
);
CREATE INDEX IF NOT EXISTS idx_events_pa ON events (pa_id);

CREATE TABLE IF NOT EXISTS pa_state (
    pa_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    status_occurred_at TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    pa_id TEXT NOT NULL,
    event_id INTEGER NOT NULL REFERENCES events(id),
    outcome TEXT NOT NULL,
    from_status TEXT,
    to_status TEXT,
    reason TEXT NOT NULL,
    logged_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_pa ON audit_log (pa_id);

CREATE TABLE IF NOT EXISTS review_queue (
    id INTEGER PRIMARY KEY,
    pa_id TEXT NOT NULL,
    event_id INTEGER NOT NULL REFERENCES events(id),
    outcome TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    resolved INTEGER NOT NULL DEFAULT 0
);
"""


class Store:
    def __init__(self, path: str) -> None:
        self.path = path
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        conn = self.conn()
        conn.executescript(SCHEMA)

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA busy_timeout=30000")
            c.execute("PRAGMA foreign_keys=ON")
            self._local.conn = c
            with self._lock:
                self._all.append(c)
        return c

    def close(self) -> None:
        with self._lock:
            for c in self._all:
                c.close()
            self._all.clear()

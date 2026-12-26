"""SQLite for the webhook outbox, send-idempotency records and the inbox of received messages.
No session or credential is ever written here."""
from __future__ import annotations

import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS outbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT NOT NULL UNIQUE, event_id TEXT NOT NULL,
  type TEXT NOT NULL, body TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt_at REAL NOT NULL, last_status_code INTEGER, last_error TEXT,
  created_at REAL NOT NULL, delivered_at REAL);
CREATE INDEX IF NOT EXISTS ix_outbox_due ON outbox(status, next_attempt_at);
CREATE TABLE IF NOT EXISTS sends(
  idem_key TEXT PRIMARY KEY, request_hash TEXT NOT NULL, status TEXT NOT NULL,
  response TEXT, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS inbox(
  id INTEGER PRIMARY KEY AUTOINCREMENT, event_key TEXT NOT NULL UNIQUE, ref TEXT NOT NULL,
  body TEXT NOT NULL, created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS ix_inbox_ref ON inbox(ref, id);
"""
_OUTBOX_FIELDS = {"status", "attempts", "next_attempt_at", "last_status_code", "last_error", "delivered_at"}


class Store:
    def __init__(self, path: str = ":memory:"):
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        if path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)

    def _x(self, sql, params=()):
        with self._lock:
            return self._db.execute(sql, params)

    def _one(self, sql, params=()):
        with self._lock:
            r = self._db.execute(sql, params).fetchone()
            return dict(r) if r else None

    def _all(self, sql, params=()):
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, params).fetchall()]

    # ---- outbox
    def outbox_insert(self, event_key, event_id, etype, body, now) -> bool:
        """False if an event with this key already exists (duplicate suppressed)."""
        cur = self._x("INSERT OR IGNORE INTO outbox(event_key,event_id,type,body,status,next_attempt_at,created_at)"
                      " VALUES(?,?,?,?,'pending',?,?)", (event_key, event_id, etype, body, now, now))
        return cur.rowcount == 1

    def outbox_claim_due(self, now, limit=100):
        with self._lock:
            rows = self._all("SELECT * FROM outbox WHERE status='pending' AND next_attempt_at<=? "
                             "ORDER BY id LIMIT ?", (now, limit))
            for r in rows:
                self._x("UPDATE outbox SET status='sending' WHERE id=?", (r["id"],))
        return rows

    def outbox_update(self, oid, **fields):
        bad = set(fields) - _OUTBOX_FIELDS
        if bad:
            raise ValueError(bad)
        self._x(f"UPDATE outbox SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?",
                tuple(fields.values()) + (oid,))

    def outbox_recover(self) -> int:
        # at-least-once: a delivery interrupted mid-flight is retried; receivers dedupe on event id
        return self._x("UPDATE outbox SET status='pending' WHERE status='sending'").rowcount

    def outbox_list(self, status=None, limit=100):
        if status:
            return self._all("SELECT * FROM outbox WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit))
        return self._all("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,))

    def outbox_replay_failed(self, now) -> int:
        return self._x("UPDATE outbox SET status='pending', attempts=0, next_attempt_at=? WHERE status='failed'",
                       (now,)).rowcount

    def purge(self, delivered_before: float, sends_before: float) -> None:
        self._x("DELETE FROM outbox WHERE status='delivered' AND delivered_at<?", (delivered_before,))
        self._x("DELETE FROM sends WHERE created_at<?", (sends_before,))

    # ---- inbox
    def inbox_insert(self, event_key, ref, body, now) -> None:
        self._x("INSERT OR IGNORE INTO inbox(event_key,ref,body,created_at) VALUES(?,?,?,?)",
                (event_key, ref, body, now))

    def inbox_list(self, ref, after, limit):
        return self._all("SELECT id, body FROM inbox WHERE ref=? AND id>? ORDER BY id LIMIT ?", (ref, after, limit))

    def inbox_purge(self, before: float) -> None:
        self._x("DELETE FROM inbox WHERE created_at<?", (before,))

    # ---- send idempotency
    def send_get(self, key):
        return self._one("SELECT * FROM sends WHERE idem_key=?", (key,))

    def send_begin(self, key, request_hash, now):
        self._x("INSERT INTO sends(idem_key,request_hash,status,created_at) VALUES(?,?,'in_progress',?)",
                (key, request_hash, now))

    def send_finish(self, key, status, response_json):
        self._x("UPDATE sends SET status=?, response=? WHERE idem_key=?", (status, response_json, key))

    def send_recover(self, response_json) -> int:
        """Sends in flight when the process died: delivery state is genuinely unknown."""
        return self._x("UPDATE sends SET status='unknown', response=? WHERE status='in_progress'",
                       (response_json,)).rowcount

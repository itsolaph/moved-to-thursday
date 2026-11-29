"""SQLite state: history, processed messages, changes, needs-you, quarantine, append-only audit."""
from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS processed(message_id TEXT PRIMARY KEY, run_id TEXT, outcome TEXT, event_uid TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY AUTOINCREMENT, change_id TEXT, run_id TEXT, uid TEXT,
  ics_before TEXT, etag_before TEXT, ics_after TEXT, etag_after TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS changes(change_id TEXT PRIMARY KEY, run_id TEXT, message_id TEXT, uid TEXT, action TEXT,
  quote TEXT, status TEXT, ts TEXT, undone_by TEXT);
CREATE TABLE IF NOT EXISTS needs_you(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, message_id TEXT, kind TEXT,
  question TEXT, status TEXT DEFAULT 'open', ts TEXT);
CREATE TABLE IF NOT EXISTS quarantine(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, message_id TEXT, sender TEXT,
  reasons TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS runs(run_id TEXT PRIMARY KEY, started TEXT, ended TEXT, status TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, seq INTEGER, ts TEXT, type TEXT, body TEXT);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT,'audit is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT,'audit is append-only'); END;
-- INSERT OR REPLACE would overwrite a row without firing the DELETE trigger (SQLite skips it unless recursive triggers are on)
CREATE TRIGGER IF NOT EXISTS audit_no_replace BEFORE INSERT ON audit WHEN EXISTS(SELECT 1 FROM audit WHERE id=NEW.id)
  BEGIN SELECT RAISE(ABORT,'audit is append-only'); END;
"""


class DB:
    def __init__(self, path: str | Path = ":memory:"):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.file = str(path) != ":memory:"
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if str(path) != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")  # dashboard and agent share the file
                self.conn.execute("PRAGMA busy_timeout=5000")
            self.conn.executescript(SCHEMA)

    def execute(self, sql: str, args: tuple = (), durable: bool = True):
        """Run and commit one statement. `durable` statements (history snapshots, changes, processed ids, questions) are fsynced
        before this returns; the audit mirror is not (WAL + synchronous=NORMAL): its JSONL twin is not fsynced either, and the next
        durable commit syncs everything written before it."""
        with self.lock:
            if self.file:
                self.conn.execute("PRAGMA synchronous=FULL" if durable else "PRAGMA synchronous=NORMAL")
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur

    def rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        r = self.rows(sql, args)
        return r[0] if r else None

    # processed / idempotency
    def is_processed(self, message_id: str) -> bool:
        return self.one("SELECT 1 x FROM processed WHERE message_id=?", (message_id,)) is not None

    def mark_processed(self, message_id, run_id, outcome, uid, ts):
        self.execute("INSERT OR IGNORE INTO processed VALUES(?,?,?,?,?)", (message_id, run_id, outcome, uid, ts))

    def add_needs_you(self, run_id, message_id, kind, question, ts) -> int:
        return self.execute("INSERT INTO needs_you(run_id,message_id,kind,question,ts) VALUES(?,?,?,?,?)",
                            (run_id, message_id, kind, question, ts)).lastrowid

    def add_quarantine(self, run_id, message_id, sender, reasons, ts):
        self.execute("INSERT INTO quarantine(run_id,message_id,sender,reasons,ts) VALUES(?,?,?,?,?)",
                     (run_id, message_id, sender, json.dumps(reasons), ts))

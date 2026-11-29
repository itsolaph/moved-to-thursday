"""Append-only audit: JSONL trace per run (traces/run-<id>.jsonl) mirrored into SQLite."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from .db import DB


class Audit:
    def __init__(self, db: DB, run_id: str, trace_dir: str | Path):
        self.db, self.run_id = db, run_id
        self.dir = Path(trace_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path = self.dir / f"run-{run_id}.jsonl"
        self.seq = 0
        self._lock = threading.Lock()
        self.listeners: list = []
        self._held: list[tuple[dict, str]] | None = None

    def hold(self) -> None:
        """Buffer events (used for the first moments of a poll so an idle poll leaves no trace file)."""
        self._held = []

    def release(self) -> None:
        with self._lock:
            held, self._held = self._held or [], None
            for rec, line in held:
                self._write(rec, line)

    def discard(self) -> None:
        with self._lock:
            self._held = None

    def _write(self, rec: dict, line: str) -> None:
        with open(self.path, "a", encoding="utf-8") as f:  # append-only
            f.write(line + "\n")
        self.db.execute("INSERT INTO audit(run_id,seq,ts,type,body) VALUES(?,?,?,?,?)",
                        (self.run_id, rec["seq"], rec["ts"], rec["type"], line))

    def emit(self, type_: str, **body) -> dict:
        with self._lock:
            self.seq += 1
            rec = {"run": self.run_id, "seq": self.seq, "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   "type": type_, **body}
            line = json.dumps(rec, sort_keys=False, ensure_ascii=False, default=str)
            if self._held is not None:
                self._held.append((rec, line))
            else:
                self._write(rec, line)
        for fn in self.listeners:
            fn(rec)
        return rec


def read_trace(path: str | Path) -> list[dict]:
    out = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            out.append(json.loads(line))
    return out

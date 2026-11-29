"""Read-only mail access. IMAP uses EXAMINE + BODY.PEEK only; there is no store/expunge/copy/append/SMTP here."""
from __future__ import annotations

import imaplib
import re
import time
from abc import ABC, abstractmethod
from pathlib import Path


class Mailbox(ABC):
    @abstractmethod
    def fetch_new(self, seen: set[str]) -> list[tuple[str, bytes]]:
        """Return (key, raw rfc822) for messages whose key (Message-ID) is not in `seen`."""


_MID = re.compile(rb"^Message-ID:\s*(.+?)\s*$", re.I | re.M)


class ImapReader(Mailbox):
    def __init__(self, host, port, user, password, mailbox="INBOX", factory=None, timeout=15):
        self.host, self.port, self.user, self.password, self.mailbox = host, port, user, password, mailbox
        self.factory = factory or (lambda: imaplib.IMAP4(self.host, self.port, timeout=timeout))
        self.commands: list[str] = []  # audit of verbs actually issued

    def fetch_new(self, seen):
        c = self.factory()
        try:
            c.login(self.user, self.password)
            self.commands.append("LOGIN")
            typ, _ = c.select(self.mailbox, readonly=True)  # EXAMINE
            self.commands.append("EXAMINE")
            if typ != "OK":
                raise RuntimeError("EXAMINE failed")
            typ, data = c.uid("SEARCH", None, "ALL")
            self.commands.append("UID SEARCH")
            out = []
            for uid in (data[0] or b"").split():
                typ, h = c.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                self.commands.append("UID FETCH BODY.PEEK[HEADER]")
                m = _MID.search(h[0][1]) if h and h[0] else None
                key = m.group(1).decode() if m else None
                if key and key in seen:
                    continue
                typ, d = c.uid("FETCH", uid, "(BODY.PEEK[])")
                self.commands.append("UID FETCH BODY.PEEK[]")
                raw = d[0][1]
                out.append((key or "", raw))
            return out
        finally:
            try:
                c.logout()
            except Exception:
                pass


class FakeMailbox(Mailbox):
    """In-process mailbox for eval/tests. `timeouts` raises TimeoutError that many times first."""

    def __init__(self, raws: list[bytes] | None = None, timeouts: int = 0):
        self.raws = list(raws or [])
        self.timeouts = timeouts
        self.calls = 0
        self.writes = 0  # never incremented: read-only

    def fetch_new(self, seen):
        self.calls += 1
        if self.timeouts > 0:
            self.timeouts -= 1
            raise TimeoutError("IMAP timeout (simulated)")
        out = []
        for raw in self.raws:
            m = _MID.search(raw)
            key = m.group(1).decode() if m else ""
            if key and key in seen:
                continue
            out.append((key, raw))
        return out


def with_backoff(fn, *, delays=(1, 2, 4), sleep=time.sleep, on_retry=None):
    last = None
    for i, d in enumerate((0, *delays)):
        if d:
            if on_retry:
                on_retry(i, d, last)
            sleep(d)
        try:
            return fn()
        except (TimeoutError, OSError, imaplib.IMAP4.abort) as e:
            last = e
    raise last


def read_drop(folder: Path) -> list[tuple[str, str]]:
    if not folder.exists():
        return []
    out = []
    for p in sorted(folder.iterdir()):
        if p.is_file() and p.suffix.lower() in {".txt", ".html", ".htm", ".csv", ".json", ".md"}:
            out.append((p.name, p.read_text(encoding="utf-8", errors="replace")))
    return out

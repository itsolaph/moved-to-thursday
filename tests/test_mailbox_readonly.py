"""IMAP adapter is read-only; no SMTP/send code exists in the agent package; timeouts back off."""
import imaplib
import re
from pathlib import Path

import pytest

from mtt.mailbox import FakeMailbox, ImapReader, with_backoff

SRC = Path("src/mtt")


class FakeImap:
    """Records every IMAP verb. Fails the test if a mutating verb is attempted."""
    log: list[str] = []

    def __init__(self):
        self.msgs = {b"1": b"Message-ID: <a@x>\r\nFrom: a@b.example\r\nSubject: s\r\n\r\nhi", b"2": b"Message-ID: <b@x>\r\n\r\nyo"}

    def login(self, u, p):
        self.log.append("LOGIN")
        return "OK", []

    def select(self, mailbox, readonly=False):
        self.log.append(f"SELECT readonly={readonly}")
        return "OK", [b"2"]

    def uid(self, cmd, *args):
        self.log.append(f"UID {cmd} {args[1:] if len(args) > 1 else ''}")
        if cmd == "SEARCH":
            return "OK", [b" ".join(self.msgs)]
        assert cmd == "FETCH", f"mutating verb {cmd}"
        raw = self.msgs[args[0]]
        if "HEADER" in args[1]:
            return "OK", [(b"hdr", raw.split(b"\r\n\r\n")[0])]
        assert "BODY.PEEK" in args[1], "must not set \\Seen"
        return "OK", [(b"body", raw)]

    def logout(self):
        return "BYE", []

    def store(self, *a):
        raise AssertionError("STORE")

    def expunge(self):
        raise AssertionError("EXPUNGE")


def test_imap_uses_examine_and_body_peek_only():
    FakeImap.log = []
    r = ImapReader("h", 1, "u", "p", factory=FakeImap)
    out = r.fetch_new(set())
    assert [k for k, _ in out] == ["<a@x>", "<b@x>"]
    assert "SELECT readonly=True" in FakeImap.log
    assert all(ln.split()[0] in ("LOGIN", "SELECT", "UID") for ln in FakeImap.log)
    assert not any(v in " ".join(r.commands) for v in ("STORE", "EXPUNGE", "COPY", "APPEND", "DELETE"))


def test_already_seen_message_ids_are_not_refetched():
    FakeImap.log = []
    out = ImapReader("h", 1, "u", "p", factory=FakeImap).fetch_new({"<a@x>"})
    assert [k for k, _ in out] == ["<b@x>"]
    assert not any("BODY.PEEK[]" in ln and "(b'1'" in ln for ln in FakeImap.log)


def test_mailbox_module_issues_no_mutating_imap_verbs():
    t = (SRC / "mailbox.py").read_text()
    code = "\n".join(ln for ln in t.splitlines() if not ln.lstrip().startswith(("#", '"""')))
    assert not re.search(r"\bc\.(store|expunge|copy|append|delete|create|rename|move)\(", code)
    assert not re.search(r'uid\(\s*"(STORE|COPY|MOVE|EXPUNGE)', code, re.I)
    assert "readonly=True" in code and "BODY.PEEK" in code and "BODY[" not in code.replace("BODY.PEEK[", "")


def test_no_smtp_or_send_code_anywhere_in_the_agent_package():
    for p in SRC.glob("*.py"):
        t = p.read_text()
        assert not re.search(r"smtplib|sendmail|send_message|aiosmtplib|SMTP\(", t), p


def test_fake_mailbox_has_no_write_counter_movement():
    fm = FakeMailbox([b"Message-ID: <q@x>\n\nhi"])
    fm.fetch_new(set())
    assert fm.writes == 0


def test_backoff_retries_with_growing_delays_then_succeeds():
    calls, sleeps = [], []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise TimeoutError("t")
        return "ok"
    assert with_backoff(flaky, delays=(1, 2, 4), sleep=sleeps.append) == "ok"
    assert sleeps == [1, 2]


def test_backoff_gives_up_after_the_last_delay():
    sleeps = []
    with pytest.raises(TimeoutError):
        with_backoff(lambda: (_ for _ in ()).throw(TimeoutError("t")), delays=(1, 2), sleep=sleeps.append)
    assert sleeps == [1, 2]


def test_imap_abort_is_retried():
    n = []

    def f():
        n.append(1)
        if len(n) == 1:
            raise imaplib.IMAP4.abort("socket")
        return 1
    assert with_backoff(f, delays=(1,), sleep=lambda s: None) == 1

"""Wiring: build an Agent from Settings. Adapters can be injected (in-process fakes) or default to real IMAP/CalDAV."""
from __future__ import annotations

import time

from .agent import Agent
from .audit import Audit
from .calendar_store import CaldavCalendar, CalendarStore
from .config import Clock, Settings
from .db import DB
from .egress import Egress
from .kill import KillSwitch
from .llm import LLM, make_llm
from .mailbox import ImapReader, Mailbox


def build_agent(s: Settings, *, cal: CalendarStore | None = None, mailbox: Mailbox | None = None, llm: LLM | None = None,
                db: DB | None = None, kill: KillSwitch | None = None, sleep=time.sleep, record: bool = False,
                use_imap: bool = True) -> Agent:
    db = db or DB(s.db_path)
    egress = Egress(s.egress_allow())
    cal = cal or CaldavCalendar(s.caldav_url, s.caldav_user, s.caldav_password, s.caldav_calendar, egress)
    if mailbox is None and use_imap:
        mailbox = ImapReader(s.imap_host, s.imap_port, s.imap_user, s.imap_password, s.imap_mailbox)
    llm = llm or make_llm(s, egress, record=record)
    kill = kill or KillSwitch(s.kill_file)
    return Agent(s, cal, mailbox, llm, db, lambda rid: Audit(db, rid, s.trace_dir), kill, Clock(s.fixed_now), sleep=sleep,
                 egress=egress)

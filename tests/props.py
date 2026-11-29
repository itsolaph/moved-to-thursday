"""Shared Hypothesis settings and world builders for the property tests.

MTT_PROP_SCALE=<n> multiplies every example budget and switches off derandomisation (use it to hunt, e.g. `MTT_PROP_SCALE=20`).
With the default scale the runs are deterministic, so a green suite is reproducible.
"""
import os
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from hypothesis import HealthCheck, settings

from mtt.calendar_store import FakeCalendar
from mtt.config import Settings
from mtt.db import DB
from mtt.fakes import FakeLLM
from mtt.kill import KillSwitch
from mtt.mailbox import FakeMailbox
from mtt.runtime import build_agent
from mtt.scenario import build_eml, event_ics

SCALE = int(os.environ.get("MTT_PROP_SCALE", "1"))
NOW_ISO = "2026-11-27T12:00:00+00:00"
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)


def prop(n: int):
    """settings() for a test that gets about n examples at scale 1."""
    return settings(max_examples=n * SCALE, deadline=None, derandomize=SCALE == 1, database=None,
                    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large, HealthCheck.filter_too_much])


@contextmanager
def tmpdir():
    with tempfile.TemporaryDirectory(prefix="mtt-prop-") as d:
        yield Path(d)


def move_script(i: int, uid: str | None = None) -> list[dict]:
    return [{"tool": "propose_change", "args": {"uid": uid or f"evt-{i}@mtt.test",
             "patch": {"action": "move", "new_date": None, "date_ref": "thursday", "new_time": "15:00", "tz": None},
             "evidence_quote": f"Move sync {i} to Thursday at 15:00"}}]


def mini_world(n: int, bodies: dict[int, str] | None = None, scripts: dict[int, list] | None = None) -> dict:
    """n events, each organised by its own sender, one email per event asking for a move to Thursday 15:00."""
    bodies, scripts = bodies or {}, scripts or {}
    events = [dict(uid=f"evt-{i}@mtt.test", summary=f"Sync {i}", start=f"2026-12-0{(i % 2) + 1}T11:00", tz="Europe/London",
                   organizer=f"org{i}@example.com", attendees=["you@agentware.test"]) for i in range(n)]
    emails = [dict(**{"from": f"org{i}@example.com"}, subject=f"Sync {i}", body=bodies.get(i, f"Move sync {i} to Thursday at 15:00."),
                   date=f"Fri, 27 Nov 2026 0{8 + (i % 2)}:{10 + i:02d}:00 +0000", message_id=f"<m{i}@mail.example.com>")
              for i in range(n)]
    llm = {f"<m{i}@mail.example.com>": scripts.get(i, move_script(i)) for i in range(n)}
    return dict(now=NOW_ISO, events=events, emails=emails, llm=llm)


def make_agent(root: Path, world: dict, llm=None, kill=None, settings_kw: dict | None = None, mailbox=None, egress=True):
    s = replace(Settings(), state_dir=root / "state", trace_dir=root / "traces", drop_dir=root / "drop",
                kill_file=root / "state" / "KILL", fixed_now=world["now"], cache_dir=root / "cache", **(settings_kw or {}))
    cal = FakeCalendar()
    for e in world["events"]:
        cal.load(event_ics(e))
    mb = mailbox if mailbox is not None else FakeMailbox([build_eml(e) for e in world["emails"]])
    agent = build_agent(s, cal=cal, mailbox=mb, llm=llm or FakeLLM(world["llm"]), db=DB(":memory:"),
                        kill=kill or KillSwitch(s.kill_file), sleep=lambda x: None)
    return s, cal, agent


def trace_records(trace_dir: Path) -> list[dict]:
    from mtt.audit import read_trace
    return [r for p in sorted(trace_dir.glob("run-*.jsonl")) for r in read_trace(p)]

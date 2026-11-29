"""Counterexamples found while hunting invariants (docs/invariants.md, C1-C7). Each test failed before its fix."""
from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st
from props import NOW, make_agent, mini_world, prop, tmpdir

from mtt.audit import Audit
from mtt.calendar_store import FakeCalendar
from mtt.changes import Plan, apply_change, undo_change
from mtt.db import DB
from mtt.events import rewrite_ics
from mtt.kill import KillSwitch
from mtt.scenario import event_ics


# ---- C1: undo refuses what it cannot undo instead of raising
@prop(15)
@given(prefix=st.sampled_from(["undo-", "undo-undo-", "x"]), mover=st.booleans())
def test_c1_undoing_an_undo_record_or_a_derived_id_is_refused_not_a_crash(prefix, mover):
    cal, db = FakeCalendar(), DB(":memory:")
    cal.load(event_ics(dict(uid="evt-0@mtt.test", summary="Sync", start="2026-12-03T10:00", tz="Europe/London", organizer="o@x.example", attendees=[])))
    ns = datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc)
    with tmpdir() as root:
        audit = Audit(db, "t", root)
        r = apply_change(cal, db, audit, KillSwitch(), run_id="t", message_id="<m>", uid="evt-0@mtt.test", action="move", quote="q", now=NOW,
                         plan_fn=lambda f: Plan("write", rewrite_ics(f.ics, new_start=ns, new_end=ns + timedelta(minutes=30), now=NOW, sequence_floor=f.sequence),
                                                lambda a: a.start == ns))
        assert undo_change(cal, db, audit, r.change_id, NOW)[0]
        state = cal.get_event("evt-0@mtt.test").ics
        ok, msg = undo_change(cal, db, audit, prefix + r.change_id, NOW)  # "undo-chg-..." is a real history row without a `changes` row
        assert not ok and msg
        assert cal.get_event("evt-0@mtt.test").ics == state



# ---- C2: mail without a Message-ID is not re-queued on every poll
@prop(10)
@given(polls=st.integers(2, 4))
def test_c2_an_email_without_message_id_is_processed_once_and_later_polls_are_idle(polls):
    from mtt.mailbox import FakeMailbox
    from mtt.scenario import build_eml
    w = mini_world(1)
    raw = b"".join(ln for ln in build_eml(w["emails"][0]).splitlines(keepends=True) if not ln.lower().startswith(b"message-id:"))
    assert b"Message-ID" not in raw
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w, mailbox=FakeMailbox([raw]))
        assert agent.run_once("first").messages == 1
        files = sorted(p.name for p in (root / "traces").glob("*"))
        for i in range(polls):
            S = agent.run_once(f"later-{i}")
            assert S.status == "idle" and S.messages == 0 and S.duplicates == 0
        assert sorted(p.name for p in (root / "traces").glob("*")) == files


# ---- C3: a cancel is re-checked against policy on the fresh event, like a move
def racy_calendar(world, moved_to):
    from mtt.calendar_store import FakeCalendar
    from mtt.events import parse_event, rewrite_ics

    class Racy(FakeCalendar):
        """Someone moves the event to `moved_to` between our read and our first PUT (the PUT then gets a 412)."""
        raced = False

        def put_event(self, uid, ics, if_match):
            if not self.raced:
                self.raced = True
                cur, n = self._data[uid]
                ev = parse_event(cur)
                self._data[uid] = (rewrite_ics(cur, new_start=moved_to, new_end=moved_to + (ev.end - ev.start), now=NOW), n + 1)
            return super().put_event(uid, ics, if_match)
    cal = Racy()
    for e in world["events"]:
        cal.load(event_ics(e))
    return cal


@prop(12)
@given(action=st.sampled_from(["cancel", "move"]), minutes_away=st.integers(1, 119))
def test_c3_a_write_is_blocked_when_a_concurrent_edit_brought_the_event_inside_the_lead_time(action, minutes_away):
    patch = {"action": "cancel"} if action == "cancel" else {"action": "move", "date_ref": "thursday", "new_time": "15:00"}
    script = [{"tool": "propose_change", "args": {"uid": "evt-0@mtt.test", "patch": patch, "evidence_quote": "Move sync 0 to Thursday at 15:00"}}]
    w = mini_world(1, scripts={0: script})
    w["events"][0]["start"] = "2026-11-27T15:30"
    with tmpdir() as root:
        _, _, agent = make_agent(root, w)
        agent.cal = racy_calendar(w, NOW + timedelta(minutes=minutes_away))
        S = agent.run_once("r1")
        e = agent.cal.get_event("evt-0@mtt.test")
        assert list(S.outcomes.values()) == ["needs_you:blocked"] and e.status == "CONFIRMED" and S.applied == 0

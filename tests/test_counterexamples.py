"""Counterexamples found while hunting invariants (docs/invariants.md, C1-C7). Each test failed before its fix."""
from datetime import datetime, timedelta, timezone

from hypothesis import given
from hypothesis import strategies as st
from props import NOW, prop, tmpdir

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


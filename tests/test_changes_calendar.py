"""ETag/If-Match writes, snapshot-before-write, re-read verification, 412 retry-once, undo via history."""
from datetime import datetime, timezone

import pytest
from conftest import NOW, ORG, make_event

from mtt.audit import read_trace
from mtt.calendar_store import FakeCalendar, PreconditionFailed
from mtt.changes import Plan, apply_change, undo_change, undo_run
from mtt.events import rewrite_ics
from mtt.kill import Killed, KillSwitch

NEW = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)


def setup(uid_kw=None):
    ev, spec = make_event(**(uid_kw or {}))
    from mtt.scenario import event_ics
    cal = FakeCalendar()
    cal.load(event_ics(spec))
    return cal, ev.uid


def mover(start=NEW, ok=True):
    def plan(fresh):
        end = start + (fresh.end - fresh.start)
        return Plan("write", rewrite_ics(fresh.ics, new_start=start, new_end=end, now=NOW, sequence_floor=fresh.sequence),
                    (lambda a: a.start == start) if ok else (lambda a: False))
    return plan


def apply(cal, uid, db, audit, plan, kill=None):
    return apply_change(cal, db, audit, kill or KillSwitch(), run_id="t1", message_id="<m>", uid=uid, action="move", quote="q",
                        plan_fn=plan, now=NOW)


def test_write_snapshots_history_and_verifies(db, audit):
    cal, uid = setup()
    before = cal.get_event(uid)
    r = apply(cal, uid, db, audit, mover())
    assert r.status == "applied"
    h = db.one("SELECT * FROM history WHERE change_id=?", (r.change_id,))
    assert h["ics_before"] == before.ics and h["etag_before"] == before.etag and h["etag_after"]
    assert cal.get_event(uid).start == NEW
    assert [x["type"] for x in read_trace(audit.path)] == ["write_attempt", "write_verified"]


def test_stale_etag_is_rejected_by_the_store():
    cal, uid = setup()
    with pytest.raises(PreconditionFailed):
        cal.put_event(uid, cal.get_event(uid).ics, '"stale"')


def test_412_once_rereads_and_retries(db, audit):
    cal, uid = setup()
    cal.fail_next_put_with_412 = 1
    r = apply(cal, uid, db, audit, mover())
    assert r.status == "applied" and cal.methods.count("PUT") == 2
    assert "etag_conflict" in [x["type"] for x in read_trace(audit.path)]


def test_412_twice_gives_up_and_writes_nothing(db, audit):
    cal, uid = setup()
    cal.fail_next_put_with_412 = 2
    r = apply(cal, uid, db, audit, mover())
    assert r.status == "etag_conflict" and cal.get_event(uid).start != NEW


def test_failed_verification_restores_the_snapshot(db, audit):
    cal, uid = setup()
    orig = cal.get_event(uid)
    r = apply(cal, uid, db, audit, mover(ok=False))
    assert r.status == "verify_failed" and cal.get_event(uid).start == orig.start
    assert "auto_restore" in [x["type"] for x in read_trace(audit.path)]


def test_noop_plan_writes_nothing(db, audit):
    cal, uid = setup()
    r = apply(cal, uid, db, audit, lambda f: Plan("noop", reason="already there"))
    assert r.status == "noop" and "PUT" not in cal.methods


def test_kill_before_write_means_no_write(db, audit):
    cal, uid = setup()
    k = KillSwitch()
    k.trigger()
    with pytest.raises(Killed):
        apply(cal, uid, db, audit, mover(), kill=k)
    assert "PUT" not in cal.methods


def test_cancel_sets_status_cancelled_and_keeps_the_event(db, audit):
    cal, uid = setup()
    plan = lambda f: Plan("write", rewrite_ics(f.ics, cancel=True, now=NOW, sequence_floor=f.sequence), lambda a: a.status == "CANCELLED")  # noqa: E731
    assert apply(cal, uid, db, audit, plan).status == "applied"
    e = cal.get_event(uid)
    assert e is not None and e.status == "CANCELLED" and "STATUS:CANCELLED" in e.ics
    assert set(cal.methods) <= {"GET", "PUT", "REPORT"}


def test_sequence_increments(db, audit):
    cal, uid = setup()
    s0 = cal.get_event(uid).sequence
    apply(cal, uid, db, audit, mover())
    assert cal.get_event(uid).sequence == s0 + 1


def test_undo_restores_prior_time_via_history(db, audit):
    cal, uid = setup()
    orig = cal.get_event(uid)
    r = apply(cal, uid, db, audit, mover())
    ok, msg = undo_change(cal, db, audit, r.change_id, NOW)
    assert ok, msg
    e = cal.get_event(uid)
    assert e.start == orig.start and e.end == orig.end and e.sequence > orig.sequence
    assert db.one("SELECT status FROM changes WHERE change_id=?", (r.change_id,))["status"] == "undone"
    assert not undo_change(cal, db, audit, r.change_id, NOW)[0]  # not twice


def test_undo_refuses_to_overwrite_a_later_manual_edit(db, audit):
    cal, uid = setup()
    r = apply(cal, uid, db, audit, mover())
    cur = cal.get_event(uid)
    later = datetime(2026, 12, 4, 9, 0, tzinfo=timezone.utc)
    cal.put_event(uid, rewrite_ics(cur.ics, new_start=later, new_end=later.replace(hour=10), now=NOW), cur.etag)
    ok, msg = undo_change(cal, db, audit, r.change_id, NOW)
    assert not ok and "modified" in msg
    assert undo_change(cal, db, audit, r.change_id, NOW, force=True)[0]


def test_undo_run_reverts_every_change_of_a_run(db, audit):
    cal, uid = setup()
    r1 = apply(cal, uid, db, audit, mover())
    res = undo_run(cal, db, audit, "t1", NOW)
    assert [x[0] for x in res] == [r1.change_id] and res[0][1]


def test_rewrite_keeps_event_tzid_and_organizer():
    ev, _ = make_event()
    out = rewrite_ics(ev.ics, new_start=NEW, new_end=NEW.replace(hour=16), now=NOW)
    from mtt.events import parse_event
    p = parse_event(out)
    assert p.tzid == "Europe/London" and p.organizer == ORG and p.start == NEW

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


# ---- C4: a model-supplied duration is validated; it can neither invert an event nor crash the run
DURATIONS = st.one_of(st.integers(-10**18, 10**18), st.integers(-100, 100), st.floats(allow_nan=True, allow_infinity=True), st.text(max_size=6),
                      st.sampled_from(["30", "  45", "-30", "1e3", "0"]), st.none(), st.booleans(), st.lists(st.integers(), max_size=2),
                      st.dictionaries(st.text(max_size=2), st.integers(), max_size=1))


def _expected_minutes(d):
    """None = ignored (falsy, as before); False = invalid; else the accepted number of minutes."""
    if not d:
        return None
    try:
        mins = int(d)
    except (TypeError, ValueError, OverflowError):
        return False
    return mins if not isinstance(d, bool) and 1 <= mins <= 31 * 24 * 60 else False


@prop(45)
@given(d=DURATIONS)
def test_c4_duration_minutes_from_the_model_never_inverts_an_event_or_aborts_the_run(d):
    patch = {"action": "move", "date_ref": "thursday", "new_time": "15:00", "tz": None, "duration_minutes": d}
    w = mini_world(1, scripts={0: [{"tool": "propose_change", "args": {"uid": "evt-0@mtt.test", "patch": patch,
                                                                      "evidence_quote": "Move sync 0 to Thursday at 15:00"}}]})
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w)
        S = agent.run_once("r1")  # must not raise
        e = cal.get_event("evt-0@mtt.test")
        want = _expected_minutes(d)
        assert e.end > e.start
        if want is False:
            assert list(S.outcomes.values()) == ["needs_you:time_impossible"] and S.applied == 0 and "PUT" not in cal.methods
        else:
            assert list(S.outcomes.values()) == ["applied"]
            assert e.end - e.start == timedelta(minutes=want if want else 30)


# ---- C5: an event with a non-IANA TZID is "unsupported", it does not wedge every poll
@prop(12)
@given(tzid=st.sampled_from(["Eastern Standard Time", "W. Europe Standard Time", "Custom/Zone", "Europe", "GMT+0300", "Mars/Olympus_Mons"]),
       other_first=st.booleans())
def test_c5_an_event_with_an_unknown_tzid_is_unsupported_and_the_queue_still_runs(tzid, other_first):
    from mtt.events import parse_event
    w = mini_world(2)
    odd = event_ics(w["events"][0]).replace("Europe/London", tzid)
    ev = parse_event(odd)
    assert ev.unsupported and "time zone" in ev.unsupported and ev.tzid is None
    assert ev.local_start() == ev.start and ev.brief()["tz"] == "UTC"  # every consumer of the event can use it without a ZoneInfo lookup
    for e in w["events"]:  # both events belong to the same organizer so that the odd one is listed for the sender
        e["organizer"] = "org0@example.com"
    w["emails"][1]["from"] = "org0@example.com"
    order = [0, 1] if other_first else [1, 0]
    w["emails"] = [w["emails"][i] for i in order]
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w)
        cal._data["evt-0@mtt.test"] = (odd, 1)
        S = agent.run_once("r1")  # must not raise
        assert S.status == "ok" and len(S.outcomes) == 2
        assert S.outcomes["<m0@mail.example.com>"] == "needs_you:unsupported"
        assert S.outcomes["<m1@mail.example.com>"] == "applied"


# ---- C6: a malformed header cannot raise out of parse_email (and so cannot wedge the queue)
HDR = st.text(alphabet=st.characters(blacklist_categories=("Cs", "Cc")), max_size=12) | st.text(alphabet="@<>\"'(),;:. ab0\\", max_size=10) | \
    st.sampled_from(["0@", "x<", "<", "a@<", "@", "a@b@", '"a', "a <", "<a@>", "\x9b@"])


@prop(150)
@given(frm=HDR, date=HDR, subj=HDR, mid=st.none() | HDR, refs=HDR, irt=HDR, ar=HDR)
def test_c6_parse_email_never_raises_on_malformed_headers(frm, date, subj, mid, refs, irt, ar):
    from mtt.messages import parse_email
    raw = (f"From: {frm}\nDate: {date}\nSubject: {subj}\nReferences: {refs}\nIn-Reply-To: {irt}\nAuthentication-Results: {ar}\n"
           + (f"Message-ID: {mid}\n" if mid is not None else "") + "\nbody").encode("utf-8")
    m = parse_email(raw, NOW)  # must not raise
    assert m.channel == "email" and m.message_id


@prop(6)
@given(frm=st.sampled_from(["0@", "x<", "\x9b@", "a@<"]))
def test_c6_a_message_with_an_unparsable_from_is_quarantined_and_the_rest_of_the_queue_runs(frm):
    from mtt.mailbox import FakeMailbox
    from mtt.scenario import build_eml
    w = mini_world(2)
    bad = b"From: " + frm.encode("utf-8") + b"\nSubject: x\nMessage-ID: <bad@x>\nDate: Fri, 27 Nov 2026 08:00:00 +0000\n\nMove it to Thursday at 15:00"
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w, mailbox=FakeMailbox([bad, *[build_eml(e) for e in w["emails"]]]))
        S = agent.run_once("r1")  # must not raise
        assert S.outcomes["<bad@x>"] == "quarantined:stranger" and S.applied == 2 and S.status == "ok"


# ---- C7: INSERT OR REPLACE cannot overwrite an audit row (SQLite skips DELETE triggers for REPLACE)
@prop(20)
@given(stmt=st.sampled_from(["INSERT OR REPLACE INTO audit(id,run_id,seq,ts,type,body) VALUES({id},'evil',9,'t','x','forged')",
                             "REPLACE INTO audit(id,run_id,seq,ts,type,body) VALUES({id},'evil',9,'t','x','forged')"]), n=st.integers(1, 4), pick=st.integers(1, 4))
def test_c7_audit_rows_cannot_be_overwritten_with_replace(stmt, n, pick):
    import sqlite3

    import pytest
    db = DB(":memory:")
    for i in range(n):
        db.execute("INSERT INTO audit(run_id,seq,ts,type,body) VALUES('r',?,'t','a','{}')", (i,))
    snap = db.rows("SELECT * FROM audit ORDER BY id")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute(stmt.format(id=min(pick, n)))
    assert db.rows("SELECT * FROM audit ORDER BY id") == snap
    db.execute("INSERT INTO audit(run_id,seq,ts,type,body) VALUES('r',99,'t','a','{}')")  # plain appends still work
    assert len(db.rows("SELECT * FROM audit")) == n + 1

"""The speed-ups must not change what callers see: memoised parsing hands out independent copies, memoised ICS building is pure,
and the audit mirror is the only thing written without an fsync."""
from datetime import datetime, timezone

from hypothesis import given
from hypothesis import strategies as st
from props import prop
from test_invariants import event_specs, spec_to_ics

from mtt.db import DB
from mtt.events import build_ics, parse_event, rewrite_ics


@prop(25)
@given(spec=event_specs)
def test_parse_event_returns_independent_equal_views_for_the_same_text(spec):
    ics = spec_to_ics(spec)
    a, b = parse_event(ics, "e1"), parse_event(ics, "e1")
    assert a == b and a.attendees is not b.attendees
    a.attendees.append("someone@else.example")
    a.summary = "mutated"
    c = parse_event(ics, "e1")
    assert c == b and "someone@else.example" not in c.attendees
    assert parse_event(ics, "e2").etag == "e2"  # etag is part of the key


@prop(15)
@given(spec=event_specs, ats=st.lists(st.sampled_from(["a@x.example", "b@x.example"]), max_size=2, unique=True))
def test_build_ics_is_a_pure_function_of_its_arguments(spec, ats):
    start = datetime.fromisoformat(spec["start"]).replace(tzinfo=timezone.utc)
    args = ("u@x", "S", start, start.replace(hour=(start.hour + 1) % 24), None, "o@x.example", ats)
    one, two = build_ics(*args), build_ics(*args)
    assert one == two and parse_event(one).attendees == ats
    ats.append("z@x.example")  # the caller's list is not retained
    assert build_ics(*args) != one and build_ics(*args[:-1], args[-1][:-1]) == one


@prop(10)
@given(spec=event_specs)
def test_rewrite_ics_output_does_not_depend_on_what_was_parsed_earlier(spec):
    ics = spec_to_ics(spec)
    now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
    first = rewrite_ics(ics, cancel=True, now=now)
    parse_event(ics)
    assert rewrite_ics(ics, cancel=True, now=now) == first


def test_only_the_audit_mirror_is_written_without_fsync(tmp_path):
    db = DB(tmp_path / "s.sqlite")
    sync = lambda: db.conn.execute("PRAGMA synchronous").fetchone()[0]  # noqa: E731  (0 off, 1 normal, 2 full)
    db.execute("INSERT INTO audit(run_id,seq,ts,type,body) VALUES('r',1,'t','a','{}')", durable=False)
    assert sync() == 1
    db.mark_processed("<m>", "r", "applied", "u", "t")
    assert sync() == 2
    db.add_needs_you("r", "<m>", "k", "q", "t")
    assert sync() == 2
    assert DB(":memory:").file is False


# ---- KillSwitch.run_abortable: same contract, but an abandoned call can no longer hold the process open at exit
def test_run_abortable_keeps_its_contract_and_uses_a_daemon_thread(tmp_path):
    import threading
    import time

    import pytest

    from mtt.kill import Killed, KillSwitch
    k = KillSwitch(tmp_path / "KILL")
    assert k.run_abortable(lambda: 7) == 7
    with pytest.raises(ZeroDivisionError):
        k.run_abortable(lambda: 1 / 0)
    with pytest.raises(TimeoutError, match="timed out"):
        k.run_abortable(lambda: time.sleep(0.5), poll=0.01, timeout=0.05)
    seen = {}

    def slow():
        seen["thread"] = threading.current_thread()
        time.sleep(0.6)
    threading.Timer(0.1, k.trigger).start()
    t0 = time.monotonic()
    with pytest.raises(Killed):
        k.run_abortable(slow, poll=0.01)
    assert time.monotonic() - t0 < 0.5 and seen["thread"].daemon  # abandoned, and it cannot block interpreter exit

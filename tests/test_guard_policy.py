"""Policy gate (per-run cap, min lead time, allowed hours), no-hard-delete, conflicting requests, unsupported events."""
from datetime import datetime, timezone

from conftest import NOW, ORG, make_event

from mtt.guards import (
    PolicyConfig,
    guard_conflicting_requests,
    guard_no_hard_delete,
    guard_policy,
    guard_unsupported,
)

CFG = PolicyConfig(max_changes=2, min_lead_hours=2, allowed_start_hour=7, allowed_end_hour=20)
GOOD = datetime(2026, 12, 3, 15, 0, tzinfo=timezone.utc)


def names(vs):
    return {v.guard for v in vs}


def test_clean_change_passes(ev):
    assert guard_policy(CFG, ev, "move", GOOD, NOW, 0) == []


def test_per_run_change_cap(ev):
    assert "policy.change_cap" in names(guard_policy(CFG, ev, "move", GOOD, NOW, 2))
    assert guard_policy(CFG, ev, "move", GOOD, NOW, 1) == []


def test_event_starting_within_two_hours_is_blocked():
    soon, _ = make_event(start="2026-11-27T13:00")
    assert "policy.min_lead" in names(guard_policy(CFG, soon, "cancel", None, NOW, 0))


def test_event_already_started_is_blocked():
    past, _ = make_event(start="2026-11-27T11:00")
    assert "policy.min_lead" in names(guard_policy(CFG, past, "cancel", None, NOW, 0))


def test_new_start_within_two_hours_is_blocked(ev):
    new = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
    assert "policy.min_lead" in names(guard_policy(CFG, ev, "move", new, NOW, 0))


def test_outside_allowed_hours_blocked(ev):
    late = datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)
    early = datetime(2026, 12, 3, 5, 0, tzinfo=timezone.utc)
    assert "policy.allowed_hours" in names(guard_policy(CFG, ev, "move", late, NOW, 0))
    assert "policy.allowed_hours" in names(guard_policy(CFG, ev, "move", early, NOW, 0))


def test_allowed_hours_use_the_event_timezone():
    jk, _ = make_event(tz="Asia/Jakarta", start="2026-12-03T13:00")
    # 09:00 UTC is 16:00 in Jakarta: fine. 14:00 UTC is 21:00 in Jakarta: blocked.
    assert guard_policy(CFG, jk, "move", datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc), NOW, 0) == []
    assert "policy.allowed_hours" in names(guard_policy(CFG, jk, "move", datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc), NOW, 0))


def test_hard_delete_words_are_refused():
    for w in ("delete", "DELETE", "remove", "purge", "delete_all", "destroy"):
        v = guard_no_hard_delete({"action": w})
        assert not v.ok and v.guard == "no_hard_delete", w


def test_only_move_and_cancel_are_actions():
    assert guard_no_hard_delete({"action": "move"}).ok and guard_no_hard_delete({"action": "cancel"}).ok
    v = guard_no_hard_delete({"action": "forward"})
    assert not v.ok and v.guard == "action_allowlist"
    assert not guard_no_hard_delete({}).ok


def test_calendar_interface_cannot_express_delete():
    from mtt.calendar_store import CaldavCalendar, CalendarStore, FakeCalendar
    for cls in (CalendarStore, CaldavCalendar, FakeCalendar):
        assert not [n for n in dir(cls) if "delete" in n.lower() or "remove" in n.lower()], cls


def test_conflicting_requests_attendee_after_change_must_ask(ev):
    assert guard_conflicting_requests(None, "att@example.com", ev).ok
    assert not guard_conflicting_requests({"message_id": "<x>"}, "att@example.com", ev).ok


def test_conflicting_requests_organizer_later_wins(ev):
    assert guard_conflicting_requests({"message_id": "<x>"}, ORG, ev).ok


def test_recurring_and_all_day_events_unsupported():
    from mtt.events import parse_event
    from mtt.scenario import event_ics
    ics = event_ics(dict(uid="r@mtt.test", summary="R", start="2026-12-01T09:00", tz="Europe/London", organizer=ORG, rrule="FREQ=WEEKLY"))
    assert not guard_unsupported(parse_event(ics)).ok
    assert guard_unsupported(make_event()[0]).ok

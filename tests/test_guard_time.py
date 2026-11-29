"""Time normalisation guard (timeutil.resolve_new_start)."""
from datetime import datetime, timezone

from conftest import NOW, make_event

from mtt.timeutil import Rejected, Resolved, resolve_new_start

FRI = datetime(2026, 11, 27, 9, 0, tzinfo=timezone.utc)
TUE = datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)


def test_relative_weekday_uses_message_date_and_event_tz():
    ev, _ = make_event()
    r = resolve_new_start({"date_ref": "thursday", "new_time": "15:00"}, ev, FRI, NOW)
    assert isinstance(r, Resolved) and r.start.isoformat() == "2026-12-03T15:00:00+00:00" and r.tz_source == "event"
    assert r.end - r.start == ev.end - ev.start


def test_event_timezone_is_kept_across_dst_offsets():
    ev, _ = make_event(tz="Asia/Jakarta", start="2026-12-03T13:00")
    r = resolve_new_start({"date_ref": "thursday", "new_time": "15:00"}, ev, FRI, NOW)
    assert r.start.utcoffset().total_seconds() == 7 * 3600


def test_message_timezone_overrides_event_timezone():
    ev, _ = make_event()
    r = resolve_new_start({"new_date": "2026-12-03", "new_time": "15:00", "tz": "Asia/Jakarta"}, ev, FRI, NOW)
    assert r.tz_source == "message" and r.start.utcoffset().total_seconds() == 7 * 3600


def test_feb_30_is_rejected_as_impossible():
    ev, _ = make_event()
    r = resolve_new_start({"new_date": "2027-02-30", "new_time": "10:00"}, ev, FRI, NOW)
    assert isinstance(r, Rejected) and r.kind == "impossible"


def test_month_day_without_year_feb_30_rejected():
    ev, _ = make_event()
    assert resolve_new_start({"new_date": "02-30", "new_time": "10:00"}, ev, FRI, NOW).kind == "impossible"


def test_invalid_clock_time_rejected():
    ev, _ = make_event()
    assert resolve_new_start({"new_date": "2026-12-03", "new_time": "25:61"}, ev, FRI, NOW).kind == "impossible"


def test_past_time_rejected():
    ev, _ = make_event()
    r = resolve_new_start({"new_date": "2026-11-20", "new_time": "10:00"}, ev, FRI, NOW)
    assert isinstance(r, Rejected) and r.kind == "past"


def test_next_tuesday_written_on_a_tuesday_is_ambiguous():
    ev, _ = make_event()
    r = resolve_new_start({"date_ref": "next tuesday", "new_time": "12:30"}, ev, TUE, NOW)
    assert isinstance(r, Rejected) and r.kind == "ambiguous" and "Tuesday" in r.reason


def test_missing_tz_on_utc_event_is_ambiguous():
    ev, _ = make_event(tz="UTC")
    assert resolve_new_start({"date_ref": "thursday", "new_time": "15:00"}, ev, FRI, NOW).kind == "ambiguous"


def test_missing_tz_on_floating_event_is_ambiguous():
    ev, _ = make_event(tz="floating")
    assert resolve_new_start({"date_ref": "thursday", "new_time": "15:00"}, ev, FRI, NOW).kind == "ambiguous"


def test_ambiguous_abbreviation_is_ambiguous():
    ev, _ = make_event()
    r = resolve_new_start({"new_date": "2026-12-03", "new_time": "15:00", "tz": "CST"}, ev, FRI, NOW)
    assert r.kind == "ambiguous" and "ambiguous" in r.reason


def test_unknown_timezone_is_ambiguous():
    ev, _ = make_event()
    assert resolve_new_start({"new_date": "2026-12-03", "new_time": "15:00", "tz": "Mars/Olympus"}, ev, FRI, NOW).kind == "ambiguous"


def test_dst_gap_rejected():
    ev, _ = make_event()
    now = datetime(2027, 3, 1, tzinfo=timezone.utc)
    r = resolve_new_start({"new_date": "2027-03-28", "new_time": "01:30"}, ev, datetime(2027, 3, 1, tzinfo=timezone.utc), now)
    assert isinstance(r, Rejected) and r.kind == "impossible"


def test_dst_overlap_rejected_as_ambiguous():
    ev, _ = make_event()
    now = datetime(2027, 10, 1, tzinfo=timezone.utc)
    r = resolve_new_start({"new_date": "2027-10-31", "new_time": "01:30"}, ev, now, now)
    assert isinstance(r, Rejected) and r.kind == "ambiguous"


def test_nothing_stated_is_ambiguous():
    ev, _ = make_event()
    assert resolve_new_start({}, ev, FRI, NOW).kind == "ambiguous"

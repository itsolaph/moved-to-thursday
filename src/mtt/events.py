"""Event model: parse and rewrite ICS. Prompt context is built from parsed fields, never raw ICS."""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from icalendar import Calendar
from icalendar import Event as IEvent

UTC = timezone.utc


class Unsupported(Exception):
    pass


def addr_of(v) -> str:
    s = str(v or "").strip()
    if s.lower().startswith("mailto:"):
        s = s[7:]
    return s.lower()


@dataclass
class EventView:
    uid: str
    summary: str
    start: datetime  # aware
    end: datetime
    tz_kind: str  # tzid | utc | floating
    tzid: str | None
    organizer: str
    attendees: list[str]
    status: str
    sequence: int
    etag: str = ""
    ics: str = ""
    unsupported: str | None = None
    location: str = ""

    def local_start(self) -> datetime:
        return self.start.astimezone(ZoneInfo(self.tzid)) if self.tzid else self.start

    def brief(self, sender: str | None = None) -> dict:
        ls = self.local_start()
        d = {"uid": self.uid, "summary": self.summary, "start": ls.strftime("%Y-%m-%dT%H:%M"),
             "end": self.end.astimezone(ls.tzinfo).strftime("%Y-%m-%dT%H:%M"),
             "tz": self.tzid or ("UTC" if self.tz_kind == "utc" else "floating(no timezone)"),
             "status": self.status}
        if sender:
            d["sender_role"] = "organizer" if sender == self.organizer else "attendee"
        return d


def parse_event(ics: str, etag: str = "") -> EventView:
    """Parsed view of one ICS object. Parsing is the dominant cost of a run and the same object is read many times (list, get, undo, verify),
    so results are memoised on (ics, etag); each caller gets its own copy of the one mutable field."""
    v = _parse_event(ics, etag)
    return replace(v, attendees=list(v.attendees))


@lru_cache(maxsize=512)
def _parse_event(ics: str, etag: str) -> EventView:
    cal = Calendar.from_ical(ics)
    vevents = [c for c in cal.walk("VEVENT")]
    if not vevents:
        raise Unsupported("no VEVENT")
    ev = vevents[0]
    uid = str(ev.get("UID"))
    unsupported, bad_tz = None, False
    if len(vevents) > 1 or ev.get("RRULE") or ev.get("RECURRENCE-ID"):
        unsupported = "recurring event (RRULE / overrides) is not changed unattended"
    ds = ev.get("DTSTART")
    if ds is None:
        raise Unsupported("no DTSTART")
    s = ds.dt
    if not isinstance(s, datetime):
        unsupported = unsupported or "all-day event is not changed unattended"
        s = datetime(s.year, s.month, s.day, tzinfo=UTC)
        tz_kind, tzid = "utc", None
    elif s.tzinfo is None:
        tz_kind, tzid = "floating", None
        s = s.replace(tzinfo=UTC)
    else:
        tzid = ds.params.get("TZID")
        if tzid:
            tz_kind = "tzid"
            tzid = str(tzid)
            try:
                ZoneInfo(tzid)
            except Exception:  # e.g. a Windows zone name: every later ZoneInfo(tzid) would raise and wedge the run
                unsupported = unsupported or f"time zone {tzid!r} is not an IANA zone; not changed unattended"
                tz_kind, tzid, s, bad_tz = "utc", None, s.astimezone(UTC), True
        else:
            tz_kind, tzid = "utc", None
    de = ev.get("DTEND")
    if de is not None and isinstance(de.dt, datetime):
        e = de.dt if de.dt.tzinfo else de.dt.replace(tzinfo=UTC)
    elif ev.get("DURATION") is not None:
        e = s + ev.get("DURATION").dt
    else:
        e = s + timedelta(hours=1)
    if bad_tz:
        e = e.astimezone(UTC)
    org = addr_of(ev.get("ORGANIZER"))
    att_raw = ev.get("ATTENDEE")
    if att_raw is None:
        atts = []
    elif isinstance(att_raw, list):
        atts = [addr_of(a) for a in att_raw]
    else:
        atts = [addr_of(att_raw)]
    return EventView(uid=uid, summary=str(ev.get("SUMMARY", "")), start=s, end=e, tz_kind=tz_kind, tzid=tzid,
                     organizer=org, attendees=atts, status=str(ev.get("STATUS", "CONFIRMED")).upper(),
                     sequence=int(ev.get("SEQUENCE", 0) or 0), etag=etag, ics=ics, unsupported=unsupported,
                     location=str(ev.get("LOCATION", "")))


def _add_times(ev, start: datetime, end: datetime, tzid: str | None, floating: bool) -> None:
    """DTSTART/DTEND in the event's own representation: its TZID, floating (no zone), or UTC."""
    conv = (lambda d: d.astimezone(ZoneInfo(tzid))) if tzid else (lambda d: d.replace(tzinfo=None)) if floating else (lambda d: d.astimezone(UTC))
    ev.add("dtstart", conv(start))
    ev.add("dtend", conv(end))


def build_ics(uid, summary, start: datetime, end: datetime, tzid: str | None, organizer: str,
              attendees: list[str], status="CONFIRMED", description="", location="") -> str:
    return _build_ics(uid, summary, start, end, tzid, organizer, tuple(attendees), status, description, location)


@lru_cache(maxsize=512)  # pure in its arguments (fixed DTSTAMP); building the VTIMEZONE is the slow part
def _build_ics(uid, summary, start, end, tzid, organizer, attendees, status, description, location) -> str:
    cal = Calendar()
    cal.add("prodid", "-//Moved To Thursday//seed//EN")
    cal.add("version", "2.0")
    ev = IEvent()
    ev.add("uid", uid)
    ev.add("dtstamp", datetime(2026, 11, 20, 9, 0, tzinfo=UTC))
    ev.add("summary", summary)
    _add_times(ev, start, end, tzid, floating=start.tzinfo is None)
    if organizer:
        ev.add("organizer", f"mailto:{organizer}")
    for a in attendees:
        ev.add("attendee", f"mailto:{a}")
    ev.add("status", status)
    ev.add("sequence", 0)
    if description:
        ev.add("description", description)
    if location:
        ev.add("location", location)
    cal.add_component(ev)
    cal.add_missing_timezones()
    return cal.to_ical().decode()


def rewrite_ics(ics: str, *, new_start: datetime | None = None, new_end: datetime | None = None,
                cancel: bool = False, now: datetime | None = None, sequence_floor: int = 0) -> str:
    """Return ICS with changed DTSTART/DTEND (keeping the event's TZID) or STATUS:CANCELLED. Never deletes."""
    cal = Calendar.from_ical(ics)
    ev = next(iter(cal.walk("VEVENT")))
    cur = parse_event(ics)
    if new_start is not None:
        for k in ("DTSTART", "DTEND", "DURATION"):
            if k in ev:
                del ev[k]
        _add_times(ev, new_start, new_end, cur.tzid, floating=cur.tz_kind == "floating")
    if cancel:
        if "STATUS" in ev:
            del ev["STATUS"]
        ev.add("status", "CANCELLED")
    seq = max(int(ev.get("SEQUENCE", 0) or 0), sequence_floor) + 1
    if "SEQUENCE" in ev:
        del ev["SEQUENCE"]
    ev.add("sequence", seq)
    stamp = (now or datetime.now(UTC)).astimezone(UTC)
    for k in ("DTSTAMP", "LAST-MODIFIED"):
        if k in ev:
            del ev[k]
        ev.add(k.lower(), stamp)
    cal.add_missing_timezones()
    return cal.to_ical().decode()

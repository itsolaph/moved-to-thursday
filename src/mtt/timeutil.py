"""Time normalisation in code: zoneinfo, event TZ, relative dates against the Date header.
The LLM only supplies *fields as stated*; this module decides what instant they mean or rejects."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .events import EventView

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
SAFE_ABBREV = {"UTC": "UTC", "GMT": "UTC", "Z": "UTC", "WIB": "Asia/Jakarta", "JST": "Asia/Tokyo",
               "KST": "Asia/Seoul", "SGT": "Asia/Singapore", "HKT": "Asia/Hong_Kong",
               "PST": "America/Los_Angeles", "PDT": "America/Los_Angeles", "EST": "America/New_York",
               "EDT": "America/New_York", "CET": "Europe/Paris", "CEST": "Europe/Paris"}
MAX_DURATION_MINUTES = 31 * 24 * 60
AMBIGUOUS_ABBREV = {"CST", "IST", "BST", "MST", "AST", "ECT", "PT", "ET", "CT", "MT"}


@dataclass
class Resolved:
    start: datetime  # aware
    end: datetime
    tz_used: str
    tz_source: str  # message | event


@dataclass
class Rejected:
    kind: str  # impossible | past | ambiguous
    reason: str
    question: str


def _tz(name: str):
    n = name.strip()
    up = n.upper()
    if up in AMBIGUOUS_ABBREV:
        return None, f"time zone abbreviation {n!r} is ambiguous"
    if up in SAFE_ABBREV:
        return ZoneInfo(SAFE_ABBREV[up]), None
    try:
        return ZoneInfo(n), None
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None, f"unknown time zone {n!r}"


def _parse_date(s: str, base: date) -> date | str:
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s.strip())
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3]))
        except ValueError:
            return f"{s.strip()} is not a real calendar date"
    m = re.fullmatch(r"(\d{2})-(\d{2})", s.strip())
    if m:
        mo, d = int(m[1]), int(m[2])
        for y in (base.year, base.year + 1):
            try:
                c = date(y, mo, d)
            except ValueError:
                continue
            if c >= base:
                return c
        return f"{s.strip()} is not a real calendar date"
    return f"unrecognised date {s!r}"


def _relative(ref: str, base: date) -> date | tuple[str, str]:
    r = ref.strip().lower()
    if r == "today":
        return base
    if r == "tomorrow":
        return base + timedelta(days=1)
    nxt = r.startswith("next ")
    wd = r[5:] if nxt else (r[5:] if r.startswith("this ") else r)
    if wd not in WEEKDAYS:
        return ("ambiguous", f"cannot resolve relative date {ref!r}")
    target = WEEKDAYS.index(wd)
    if base.weekday() == target:
        return ("ambiguous", f"{ref!r} was written on a {wd.title()}; it could mean today, or {wd.title()} a week later")
    delta = (target - base.weekday()) % 7
    return base + timedelta(days=delta)


def resolve_new_start(patch: dict, ev: EventView, msg_date: datetime, now: datetime) -> Resolved | Rejected:
    """patch keys used: new_date (YYYY-MM-DD | MM-DD), date_ref, new_time (HH:MM), tz, duration_minutes."""
    dur = ev.end - ev.start
    if patch.get("duration_minutes"):  # model output: only a positive whole number of minutes (at most 31 days) is accepted
        try:
            mins = int(patch["duration_minutes"])
        except (TypeError, ValueError, OverflowError):
            mins = 0
        if isinstance(patch["duration_minutes"], bool) or not 1 <= mins <= MAX_DURATION_MINUTES:
            return Rejected("impossible", f"invalid duration {str(patch['duration_minutes'])[:40]!r}",
                            f"How long should '{ev.summary}' last after the move?")
        dur = timedelta(minutes=mins)
    if not (patch.get("new_date") or patch.get("date_ref") or patch.get("new_time")):
        return Rejected("ambiguous", "no new date or time was stated", f"What new date/time should '{ev.summary}' move to?")
    ev_tz = ZoneInfo(ev.tzid) if ev.tzid else None
    # 1. timezone
    if patch.get("tz"):
        tz, err = _tz(str(patch["tz"]))
        if tz is None:
            return Rejected("ambiguous", err, f"Which time zone is meant for the new time of '{ev.summary}'? ({err})")
        tz_source = "message"
    elif ev_tz is not None:
        tz, tz_source = ev_tz, "event"
    else:
        return Rejected("ambiguous", "no time zone in message and the event has no TZID (UTC/floating)",
                        f"The message gives no time zone and '{ev.summary}' has none stored: which zone is the new time in?")
    # 2. date
    msg_local = msg_date.astimezone(tz)
    base_event_local = ev.start.astimezone(tz) if ev_tz or ev.tz_kind == "utc" else ev.start
    if patch.get("new_date"):
        d = _parse_date(str(patch["new_date"]), msg_local.date())
        if isinstance(d, str):
            return Rejected("impossible", d, f"The date in the message is invalid ({d}). Which date was meant for '{ev.summary}'?")
    elif patch.get("date_ref"):
        d = _relative(str(patch["date_ref"]), msg_local.date())
        if isinstance(d, tuple):
            return Rejected("ambiguous", d[1], f"{d[1]}. Which exact date should '{ev.summary}' move to?")
    else:
        d = base_event_local.date()
    # 3. time
    if patch.get("new_time"):
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", str(patch["new_time"]).strip())
        if not m or int(m[1]) > 23 or int(m[2]) > 59:
            return Rejected("impossible", f"invalid time {patch['new_time']!r}", f"Which time was meant for '{ev.summary}'?")
        hh, mm = int(m[1]), int(m[2])
    else:
        hh, mm = base_event_local.hour, base_event_local.minute
    naive = datetime(d.year, d.month, d.day, hh, mm)
    a, b = naive.replace(tzinfo=tz, fold=0), naive.replace(tzinfo=tz, fold=1)
    if a.utcoffset() != b.utcoffset():
        rt = a.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None)
        if rt != naive:
            return Rejected("impossible", f"{naive} does not exist in {tz.key} (DST gap)", f"That local time does not exist (DST). Which time for '{ev.summary}'?")
        return Rejected("ambiguous", f"{naive} occurs twice in {tz.key} (DST overlap)", f"That local time is ambiguous (DST). Which one for '{ev.summary}'?")
    start = a
    if start.astimezone(timezone.utc) <= now.astimezone(timezone.utc):
        return Rejected("past", f"new start {start.isoformat()} is not in the future", f"The requested time for '{ev.summary}' is in the past. Which future time was meant?")
    return Resolved(start=start, end=start + dur, tz_used=getattr(tz, "key", "UTC"), tz_source=tz_source)

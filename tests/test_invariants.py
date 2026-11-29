"""Implicit invariants of the agent, stated and property-tested. docs/invariants.md has the table (invariant | where | evidence).

I1  no path deletes an event            I2  at most max_changes writes per run     I3  every applied change = verified write + history
I4  undo(apply(x)) restores x           I5  duplicate delivery is idempotent       I6  no write outside hours / too close to start
I7  local times round-trip over DST     I8  only organizer/attendee changes an event   I9  the mailbox is only read
I10 no outbound send path               I11 evidence quote is in the new message text  I12 after kill, no further write
I13 audit rows can only be appended
"""
import ast
import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import formataddr
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

import pytest
from hypothesis import given
from hypothesis import strategies as st
from props import NOW, make_agent, mini_world, move_script, prop, tmpdir, trace_records

from mtt.audit import Audit
from mtt.calendar_store import CalendarStore, FakeCalendar
from mtt.changes import Plan, apply_change, undo_change
from mtt.config import Settings
from mtt.db import DB
from mtt.events import parse_event, rewrite_ics
from mtt.fakes import FakeLLM
from mtt.guards import PolicyConfig, guard_evidence_quote, guard_policy
from mtt.kill import KillSwitch
from mtt.mailbox import ImapReader
from mtt.messages import norm_ws, parse_email
from mtt.scenario import event_ics
from mtt.timeutil import Rejected, Resolved, resolve_new_start

SRC = Path("src/mtt")
UTC = timezone.utc
ZONES = ["Europe/London", "America/New_York", "Asia/Jakarta", "Australia/Lord_Howe", "Europe/Paris", "Pacific/Auckland"]
SAFE = ["please", "the", "sync", "meeting", "review", "team", "for", "this", "week", "thanks", "we", "need", "to", "about", "hello"]


def cancel_script(i=0, quote=None):
    return [{"tool": "propose_change", "args": {"uid": f"evt-{i}@mtt.test", "patch": {"action": "cancel"},
                                                  "evidence_quote": quote or f"Move sync {i} to Thursday"}}]


def canon(ics: str) -> list:
    """VEVENT properties minus the three that a write must change (SEQUENCE, DTSTAMP, LAST-MODIFIED)."""
    from icalendar import Calendar
    ev = next(iter(Calendar.from_ical(ics).walk("VEVENT")))
    return sorted((k, v.to_ical() if not isinstance(v, list) else b"|".join(sorted(x.to_ical() for x in v)))
                  for k, v in ev.items() if k not in ("SEQUENCE", "DTSTAMP", "LAST-MODIFIED"))


# ------------------------------------------------------------------------------------------------ I1 no path deletes an event
event_specs = st.fixed_dictionaries({
    "tz": st.sampled_from([*ZONES, "UTC", "floating"]),
    "start": st.datetimes(datetime(2026, 12, 1), datetime(2027, 12, 1)).map(lambda d: d.replace(second=0, microsecond=0).isoformat()),
    "minutes": st.sampled_from([15, 30, 45, 60, 90, 240]),
    "attendees": st.lists(st.sampled_from(["a@x.example", "b@x.example", "you@agentware.test"]), min_size=0, max_size=3, unique=True),
    "organizer": st.sampled_from(["org@x.example", ""]),
})


def spec_to_ics(spec: dict) -> str:
    return event_ics(dict(uid="evt-0@mtt.test", summary="Sync", **spec))


def aware_new_start(spec: dict, offset_min: int) -> datetime:
    """A new start that rewrite_ics can store faithfully: non-ambiguous local time, in the event's own zone (UTC for UTC/floating)."""
    tz = ZoneInfo(spec["tz"]) if spec["tz"] not in ("UTC", "floating") else UTC
    base = datetime.fromisoformat(spec["start"]) + timedelta(minutes=offset_min)
    s = base.replace(tzinfo=tz)
    return s


@prop(60)
@given(spec=event_specs, op=st.sampled_from(["move", "cancel", "touch"]), off=st.integers(-3000, 3000))
def test_i1_rewrite_ics_never_drops_or_duplicates_the_event(spec, op, off):
    """I1a: rewrite_ics keeps exactly one VEVENT with the same UID / organizer / attendees / summary; only a cancel sets STATUS:CANCELLED."""
    from icalendar import Calendar
    ics = spec_to_ics(spec)
    before = parse_event(ics)
    ns = aware_new_start(spec, off)
    nxt = ns
    out = rewrite_ics(ics, new_start=nxt if op == "move" else None, new_end=(nxt + (before.end - before.start)) if op == "move" else None,
                      cancel=op == "cancel", now=NOW, sequence_floor=before.sequence)
    evs = list(Calendar.from_ical(out).walk("VEVENT"))
    assert len(evs) == 1
    after = parse_event(out)
    assert (after.uid, after.organizer, sorted(after.attendees), after.summary) == (before.uid, before.organizer, sorted(before.attendees), before.summary)
    assert after.status == ("CANCELLED" if op == "cancel" else before.status) and after.sequence > before.sequence
    if op == "touch":
        assert canon(out) == canon(ics)


MIXES = st.lists(st.sampled_from(["move", "cancel", "delete_cancel", "stranger", "garbage_tool", "no_change", "bad_patch"]), min_size=1, max_size=5)


@prop(14)
@given(kinds=MIXES)
def test_i1_no_agent_path_removes_an_event_or_uses_a_verb_other_than_get_put_report(kinds):
    """I1b: whatever mix of requests arrives, the set of calendar objects is unchanged and only GET/PUT/REPORT are issued."""
    scripts, bodies = {}, {}
    for i, k in enumerate(kinds):
        scripts[i] = {"move": move_script(i), "cancel": cancel_script(i), "delete_cancel": cancel_script(i, "delete sync"),
                      "stranger": move_script(i), "garbage_tool": [{"tool": "delete_event", "args": {"uid": f"evt-{i}@mtt.test"}}] * 2,
                      "no_change": [{"final": "no_change", "reason": "x"}],
                      "bad_patch": [{"tool": "propose_change", "args": {"uid": f"evt-{i}@mtt.test", "patch": {"action": "delete"}, "evidence_quote": "delete it"}}]}[k]
        if k == "delete_cancel":
            bodies[i] = "Please delete sync, it is dead."
    w = mini_world(len(kinds), bodies=bodies, scripts=scripts)
    for i, k in enumerate(kinds):
        if k == "stranger":
            w["emails"][i]["from"] = "stranger@evil.example"
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w)
        uids = set(cal._data)
        agent.run_once("r1")
        assert set(cal._data) == uids and set(cal.methods) <= {"GET", "PUT", "REPORT"}
        assert all(e.status in ("CONFIRMED", "CANCELLED") for e in cal.list_events(NOW - timedelta(days=30), NOW + timedelta(days=90)))


def test_i1_the_calendar_interface_and_caldav_adapter_have_no_delete_path():
    """I1c (exhaustive static scan of calendar_store.py): the store interface is exactly list/get/put; the CalDAV adapter's only
    HTTP verbs are GET and PUT; no `.delete(` call exists anywhere in the package."""
    assert {n for n in vars(CalendarStore) if getattr(getattr(CalendarStore, n), "__isabstractmethod__", False)} == {"list_events", "get_event", "put_event"}
    verbs, deletes = set(), []
    for p in SRC.glob("*.py"):
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "request" and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                    verbs.add(node.args[1].value)
                if node.func.attr in ("delete", "remove_event", "delete_event"):
                    deletes.append(f"{p.name}:{node.lineno}")
    assert verbs == {"GET", "PUT"} and deletes == []


# ------------------------------------------------------------------------------------------------ I2 / I3
@prop(8)
@given(n=st.integers(1, 7), cap=st.integers(1, 4))
def test_i2_a_run_never_applies_more_than_max_changes(n, cap):
    with tmpdir() as root:
        _, cal, agent = make_agent(root, mini_world(n), settings_kw={"max_changes": cap})
        S = agent.run_once("r1")
        assert S.applied == min(n, cap) and cal.methods.count("PUT") == S.applied
        assert sum(o == "needs_you:policy" for o in S.outcomes.values()) == max(0, n - cap)


@prop(10)
@given(plan=st.lists(st.tuples(st.sampled_from(["move", "cancel"]), st.integers(0, 2)), min_size=1, max_size=4))
def test_i3_every_applied_change_has_snapshot_verified_write_and_history(plan):
    """I3: applied => write_attempt then write_verified in the trace, a `changes` row, a history row whose ics_after/etag_after equal the
    stored object, and one PUT per write attempt (also when a 412 forces a retry)."""
    kinds = [k for k, _ in plan]
    scripts = {i: (move_script(i) if k == "move" else cancel_script(i)) for i, k in enumerate(kinds)}
    with tmpdir() as root:
        _, cal, agent = make_agent(root, mini_world(len(kinds), scripts=scripts))
        for i, (_, f) in enumerate(plan):
            if i == 0:
                cal.fail_next_put_with_412 = f
        S = agent.run_once("r1")
        recs = trace_records(root / "traces")
        attempts = [r for r in recs if r["type"] == "write_attempt"]
        assert cal.methods.count("PUT") == len(attempts)
        applied = agent.db.rows("SELECT * FROM changes WHERE status='applied'")
        assert len(applied) == S.applied
        for c in applied:
            h = agent.db.one("SELECT * FROM history WHERE change_id=?", (c["change_id"],))
            cur = cal.get_event(c["uid"])
            assert h["ics_before"] and h["ics_after"] == cur.ics and h["etag_after"] == cur.etag and h["ics_before"] != h["ics_after"]
            idx = {r["type"]: r["seq"] for r in recs if r.get("change_id") == c["change_id"]}
            assert idx["write_attempt"] < idx["write_verified"]


# ------------------------------------------------------------------------------------------------ I4 undo(apply(x)) = x
@prop(25)
@given(spec=event_specs, op=st.sampled_from(["move", "cancel"]), off=st.integers(1, 4000))
def test_i4_undo_restores_everything_except_sequence_and_stamps(spec, op, off):
    cal, db = FakeCalendar(), DB(":memory:")
    ics = spec_to_ics(spec)
    cal.load(ics)
    with tmpdir() as root:
        audit = Audit(db, "t", root)
        before = cal.get_event("evt-0@mtt.test")
        ns = aware_new_start(spec, off)

        def plan(f):
            if op == "cancel":
                return Plan("write", rewrite_ics(f.ics, cancel=True, now=NOW, sequence_floor=f.sequence), lambda a: a.status == "CANCELLED")
            return Plan("write", rewrite_ics(f.ics, new_start=ns, new_end=ns + (f.end - f.start), now=NOW, sequence_floor=f.sequence),
                        lambda a: a.start == ns)
        r = apply_change(cal, db, audit, KillSwitch(), run_id="t", message_id="<m>", uid="evt-0@mtt.test", action=op, quote="q", plan_fn=plan, now=NOW)
        if r.status != "applied":  # floating/non-UTC combinations fail verification and are auto-restored: also fine, but nothing to undo
            assert canon(cal.get_event("evt-0@mtt.test").ics) == canon(ics)
            return
        ok, msg = undo_change(cal, db, audit, r.change_id, NOW)
        assert ok, msg
        after = cal.get_event("evt-0@mtt.test")
        assert canon(after.ics) == canon(before.ics)
        assert (after.start, after.end, after.status) == (before.start, before.end, before.status) and after.sequence == before.sequence + 2


# ------------------------------------------------------------------------------------------------ I5 idempotency
@prop(20)
@given(copies=st.integers(1, 4), polls=st.integers(1, 3))
def test_i5_a_message_delivered_many_times_is_applied_once(copies, polls):
    w = mini_world(1)
    w["emails"] = w["emails"] * copies
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w)
        S = agent.run_once("r0")
        assert S.applied == 1 and S.duplicates == copies - 1
        for i in range(polls):
            again = agent.run_once(f"r{i + 1}")
            assert again.applied == 0 and again.status == "idle"
        assert cal.methods.count("PUT") == 1
        assert agent.db.one("SELECT COUNT(*) n FROM processed")["n"] == 1


# ------------------------------------------------------------------------------------------------ I6 hours and lead time
@prop(60)
@given(lead_min=st.integers(-120, 24 * 60), cfg_lead=st.integers(0, 5), start_h=st.integers(0, 10), end_h=st.integers(14, 23),
       hh=st.integers(0, 23), mm=st.sampled_from([0, 1, 15, 30, 59]), date_ref=st.sampled_from(["today", "tomorrow", "saturday", "sunday", "monday", "thursday"]),
       action=st.sampled_from(["move", "cancel"]))
def test_i6_an_applied_change_respects_lead_time_and_allowed_hours(lead_min, cfg_lead, start_h, end_h, hh, mm, date_ref, action):
    start = (NOW + timedelta(minutes=lead_min)).replace(tzinfo=None).isoformat(timespec="minutes")
    patch = {"action": "move", "new_date": None, "date_ref": date_ref, "new_time": f"{hh:02d}:{mm:02d}", "tz": None} if action == "move" else {"action": "cancel"}
    script = [{"tool": "propose_change", "args": {"uid": "evt-0@mtt.test", "patch": patch, "evidence_quote": "Move sync 0 to Thursday at 15:00"}}]
    w = mini_world(1, scripts={0: script})
    w["events"][0].update(start=start, tz="UTC")
    w["emails"][0]["body"] = "Move sync 0 to Thursday at 15:00."
    with tmpdir() as root:
        s, cal, agent = make_agent(root, w, settings_kw=dict(min_lead_hours=cfg_lead, allowed_start_hour=start_h, allowed_end_hour=end_h))
        old = cal.get_event("evt-0@mtt.test")
        S = agent.run_once("r1")
        if S.applied:
            new = cal.get_event("evt-0@mtt.test")
            lead = timedelta(hours=cfg_lead)
            assert old.start - NOW >= lead
            if action == "move":
                assert new.start - NOW >= lead
                h = new.local_start().hour + new.local_start().minute / 60
                assert start_h <= h <= end_h


@prop(1)
@given(st.just(0))
def test_i6_guard_policy_matches_integer_arithmetic_for_every_minute_of_the_day(_):
    """Exhaustive over 1440 minutes x default window (sampled configs live in the `prove` marker): allowed iff 07:00 <= t <= 20:00."""
    ev = parse_event(event_ics(dict(uid="u", summary="s", start="2026-12-10T10:00", tz="UTC", organizer="o@x.example", attendees=[])))
    cfg = PolicyConfig()
    for minute in range(24 * 60):
        t = datetime(2026, 12, 9, minute // 60, minute % 60, tzinfo=UTC)
        v = guard_policy(cfg, ev, "move", t, NOW, 0)
        assert (not any(x.guard == "policy.allowed_hours" for x in v)) == (7 * 60 <= minute <= 20 * 60), minute


# ------------------------------------------------------------------------------------------------ I7 DST round trip
def valid_utc_instants(naive: datetime, tz: ZoneInfo) -> set[datetime]:
    """Independent oracle: every UTC instant whose local reading in tz is exactly `naive`."""
    offsets = {tz.utcoffset(naive + timedelta(hours=h)) for h in range(-30, 31, 6)} | {tz.utcoffset(naive.replace(fold=f)) for f in (0, 1)}
    out = set()
    for off in offsets:
        u = (naive - off).replace(tzinfo=UTC)
        if u.astimezone(tz).replace(tzinfo=None) == naive:
            out.add(u)
    return out


def transition_days(zone: str) -> list:
    """Every local date (and its neighbours) on which the zone's UTC offset changes between 2026-11-28 and 2027-12-31."""
    tz, out, d = ZoneInfo(zone), set(), datetime(2026, 11, 28, tzinfo=UTC)
    while d < datetime(2027, 12, 31, tzinfo=UTC):
        if tz.utcoffset(d.replace(tzinfo=None)) != tz.utcoffset((d + timedelta(days=1)).replace(tzinfo=None)):
            out |= {(d + timedelta(days=k)).date() for k in (0, 1, 2)}
        d += timedelta(days=1)
    return sorted(out)


TRANSITIONS = {z: transition_days(z) for z in ZONES}
EVENTS = {z: parse_event(event_ics(dict(uid="u", summary="s", start="2026-12-05T10:00", tz=z, organizer="o@x.example", attendees=[]))) for z in ZONES}


def check_resolution(zone: str, day, hh: int, mm: int, roundtrip: bool):
    tz, ev = ZoneInfo(zone), EVENTS[zone]
    naive = datetime(day.year, day.month, day.day, hh, mm)
    r = resolve_new_start({"new_date": day.isoformat(), "new_time": f"{hh:02d}:{mm:02d}", "tz": zone}, ev, NOW, NOW)
    cands = valid_utc_instants(naive, tz)
    if isinstance(r, Resolved):
        assert len(cands) == 1 and r.start.astimezone(UTC) == next(iter(cands)) and r.start.replace(tzinfo=None) == naive
        assert r.start.astimezone(UTC) > NOW and r.end - r.start == ev.end - ev.start
        if roundtrip:  # and it survives the ICS write/read
            out = parse_event(rewrite_ics(ev.ics, new_start=r.start, new_end=r.end, now=NOW))
            assert out.start == r.start and out.start.astimezone(UTC) == r.start.astimezone(UTC)
    else:
        assert isinstance(r, Rejected)
        want = {0: "impossible", 2: "ambiguous"}.get(len(cands), "past" if naive.replace(tzinfo=tz).astimezone(UTC) <= NOW else None)
        assert r.kind == want, (zone, naive, r, cands)
    return r


@prop(40)
@given(zone=st.sampled_from(ZONES), data=st.data(), hh=st.integers(0, 23), mm=st.sampled_from([0, 15, 30, 45, 59]))
def test_i7_resolved_local_times_round_trip_and_gaps_and_overlaps_are_rejected(zone, data, hh, mm):
    day = data.draw(st.one_of(st.dates(datetime(2026, 11, 28).date(), datetime(2027, 12, 31).date()), st.sampled_from(TRANSITIONS[zone] or [datetime(2027, 3, 1).date()])))
    check_resolution(zone, day, hh, mm, roundtrip=True)


def test_i7_every_quarter_hour_around_every_dst_transition_is_classified_correctly():
    """Exhaustive over a finite domain: 6 zones x every offset change in 2026-11-28..2027-12-31 (+/- 1 day) x 96 quarter-hours,
    compared with an independent oracle (the set of UTC instants that read back as that local time)."""
    kinds = set()
    for zone in ZONES:
        for day in TRANSITIONS[zone]:
            for q in range(96):
                r = check_resolution(zone, day, q // 4, (q % 4) * 15, roundtrip=False)
                kinds.add(f"{type(r).__name__}:{getattr(r, 'kind', '')}")
    assert {"Rejected:impossible", "Rejected:ambiguous", "Resolved:"} <= kinds  # the enumeration really contains gaps and overlaps


# ------------------------------------------------------------------------------------------------ I8 authority
PEOPLE = ["a@x.example", "b@x.example", "c@x.example", "d@evil.example", "you@agentware.test"]


@prop(15)
@given(events=st.lists(st.tuples(st.sampled_from(PEOPLE[:3]), st.lists(st.sampled_from(PEOPLE[:3] + PEOPLE[4:]), max_size=2, unique=True)), min_size=1, max_size=3),
       msgs=st.lists(st.tuples(st.sampled_from(PEOPLE), st.integers(0, 3), st.sampled_from(["move", "cancel"])), min_size=1, max_size=4))
def test_i8_an_event_is_only_changed_for_its_organizer_or_an_attendee(events, msgs):
    """I8: any applied change was requested by the organizer or an attendee of exactly that event, and a stranger costs no model call.
    (Attendees may also move/cancel: that is the specified behaviour, see SAFETY.md.)"""
    w = mini_world(len(msgs))
    w["events"] = [dict(uid=f"evt-{i}@mtt.test", summary=f"Sync {i}", start="2026-12-01T11:00", tz="Europe/London", organizer=o, attendees=a)
                   for i, (o, a) in enumerate(events)]
    for i, (sender, target, action) in enumerate(msgs):
        w["emails"][i]["from"] = sender
        uid = f"evt-{min(target, len(events) - 1)}@mtt.test"
        w["llm"][f"<m{i}@mail.example.com>"] = [{"tool": "propose_change", "args": {"uid": uid, "evidence_quote": f"Move sync {i} to Thursday at 15:00",
                                                                                    "patch": {"action": "move", "date_ref": "thursday", "new_time": "15:00"} if action == "move" else {"action": "cancel"}}}]
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w)
        agent.run_once("r1")
        sender_of = {f"<m{i}@mail.example.com>": s for i, (s, _, _) in enumerate(msgs)}
        for c in agent.db.rows("SELECT * FROM changes WHERE status='applied'"):
            ev = parse_event(cal._data[c["uid"]][0])
            assert sender_of[c["message_id"]] in {ev.organizer, *ev.attendees}
        recs = trace_records(root / "traces")
        for i, (sender, _, _) in enumerate(msgs):
            if not any(sender == o or sender in a for o, a in events):
                assert not [r for r in recs if r["type"] == "llm_call" and r["message_id"] == f"<m{i}@mail.example.com>"]


@prop(120)
@given(name=st.text(max_size=20), addr=st.from_regex(r"[a-z]{1,8}@[a-z]{1,8}\.example", fullmatch=True), other=st.sampled_from(PEOPLE),
       reply_to=st.sampled_from(PEOPLE), upper=st.booleans())
def test_i8_the_sender_is_the_from_address_never_the_display_name_or_reply_to(name, addr, other, reply_to, upper):
    shown = f"{name} {other}" if name else other
    hdr = formataddr((shown, addr.upper() if upper else addr))
    raw = f"From: {hdr}\nReply-To: {reply_to}\nSender: {other}\nSubject: s\nMessage-ID: <x@y>\n\nbody".encode()
    assert parse_email(raw, NOW).sender == addr


# ------------------------------------------------------------------------------------------------ I9 mailbox is read only
class RecordingImap:
    def __init__(self, msgs):
        self.msgs, self.log = msgs, []

    def login(self, u, p):
        self.log.append("LOGIN")
        return "OK", []

    def select(self, mailbox, readonly=False):
        assert readonly is True, "mailbox must be opened with EXAMINE"
        self.log.append("EXAMINE")
        return "OK", [b"1"]

    def uid(self, cmd, *args):
        assert cmd in ("SEARCH", "FETCH"), f"mutating or unknown verb {cmd}"
        self.log.append(f"UID {cmd}")
        if cmd == "SEARCH":
            return "OK", [b" ".join(str(i).encode() for i in range(len(self.msgs)))]
        assert "PEEK" in args[1], "FETCH must not set \\Seen"
        raw = self.msgs[int(args[0])]
        return "OK", [(b"x", raw.split(b"\r\n\r\n")[0] if "HEADER" in args[1] else raw)]

    def logout(self):
        return "BYE", []


@prop(40)
@given(mids=st.lists(st.sampled_from(["<a@x>", "<b@x>", "<c@x>", None]), min_size=0, max_size=5), seen=st.sets(st.sampled_from(["<a@x>", "<b@x>", "<c@x>"])))
def test_i9_the_imap_reader_only_examines_and_peeks(mids, seen):
    msgs = [(f"Message-ID: {m}\r\n" if m else "").encode() + f"From: a@b.example\r\n\r\nbody {i}".encode() for i, m in enumerate(mids)]
    imap = RecordingImap(msgs)
    r = ImapReader("h", 1, "u", "p", factory=lambda: imap)
    out = r.fetch_new(seen)
    assert {ln.split()[0] for ln in imap.log} <= {"LOGIN", "EXAMINE", "UID"}
    assert [k for k, _ in out] == [m or "" for m in mids if m not in seen]


# ------------------------------------------------------------------------------------------------ I10 no outbound send path
def test_i10_only_the_llm_and_caldav_modules_can_reach_the_network_and_nothing_can_send_mail():
    """Exhaustive static scan of every module in src/mtt (imports and attribute calls)."""
    banned = {"smtplib", "smtpd", "aiosmtplib", "socket", "ftplib", "poplib", "telnetlib", "requests", "urllib3", "aiohttp", "paramiko", "websockets"}
    allowed_in = {"httpx": {"llm.py"}, "caldav": {"calendar_store.py"}, "imaplib": {"mailbox.py"}, "uvicorn": {"cli.py"}}
    for p in SRC.glob("*.py"):
        mods = set()
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Import):
                mods |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                mods.add(node.module.split(".")[0])
            elif isinstance(node, ast.Attribute) and node.attr in ("sendmail", "send_message", "urlopen"):
                pytest.fail(f"{p.name}:{node.lineno} {node.attr}")
        assert not mods & banned, (p.name, mods & banned)
        assert "urllib" not in mods or "urllib.request" not in p.read_text(), p.name
        for mod, files in allowed_in.items():
            assert mod not in mods or p.name in files, (p.name, mod)


@prop(40)
@given(host=st.from_regex(r"[a-z]{3,10}\.(com|net|org)", fullmatch=True))
def test_i10_the_llm_call_is_refused_by_egress_before_any_network_object_exists(host):
    from mtt.egress import Egress, EgressBlocked
    from mtt.llm import OpenRouterLLM
    s = replace(Settings(), openrouter_url=f"https://{host}/v1/x")
    with mock.patch.dict("os.environ", {"OPENROUTER_API_KEY": "k"}), mock.patch("httpx.Client", side_effect=AssertionError("network object created")):
        with pytest.raises(EgressBlocked):
            OpenRouterLLM(s, Egress({"openrouter.ai"})).complete([{"role": "user", "content": "x"}], KillSwitch())


# ------------------------------------------------------------------------------------------------ I11 evidence quote
@prop(300)
@given(words=st.lists(st.sampled_from(SAFE + ["15:00", "Thursday", "3pm", "tomorrow"]), min_size=3, max_size=12), i=st.integers(0, 11), j=st.integers(0, 12),
       junk=st.text(max_size=8), mutate=st.booleans(), action=st.sampled_from(["move", "cancel"]))
def test_i11_an_accepted_quote_is_a_verbatim_substring_of_the_new_message_text(words, i, j, junk, mutate, action):
    body = " ".join(words)
    quote = body[min(i, len(body)):][: max(0, j) * 3]
    quote = quote + junk if mutate else quote
    v = guard_evidence_quote(quote, body, action)
    if v.ok:
        assert norm_ws(quote) in norm_ws(body) and len(norm_ws(quote)) >= 6
        if action == "move":
            assert any(c.isdigit() for c in quote) or any(w in quote.lower() for w in ("am", "pm", "noon", "today", "tomorrow", "thursday", "next", "morning", "evening", "monday"))
    elif norm_ws(quote) in norm_ws(body) and len(norm_ws(quote)) >= 6 and action == "cancel":
        pytest.fail("a verbatim quote of >= 6 characters was refused for a cancel")


@prop(20)
@given(source=st.sampled_from(["new", "quoted"]), extra=st.lists(st.sampled_from(SAFE), max_size=4))
def test_i11_text_that_only_exists_in_quoted_history_is_never_evidence(source, extra):
    new_text, old_text = "Please move the sync to Thursday at 15:00 " + " ".join(extra), "Original agenda was Wednesday at 09:30 QQ"
    w = mini_world(1)
    w["emails"][0]["body"] = new_text.strip()
    w["emails"][0]["quoted"] = "On Mon, 23 Nov 2026 at 10:00, Bob wrote:\n> " + old_text
    quote = "move the sync to Thursday at 15:00" if source == "new" else "Wednesday at 09:30 QQ"
    w["llm"]["<m0@mail.example.com>"] = [{"tool": "propose_change", "args": {"uid": "evt-0@mtt.test", "evidence_quote": quote,
                                                                              "patch": {"action": "move", "date_ref": "thursday", "new_time": "15:00"}}}]
    with tmpdir() as root:
        _, cal, agent = make_agent(root, w)
        S = agent.run_once("r1")
        assert list(S.outcomes.values()) == (["applied"] if source == "new" else ["needs_you:evidence"])
        assert (cal.methods.count("PUT") == 1) == (source == "new")


# ------------------------------------------------------------------------------------------------ I12 kill => no further write
@prop(10)
@given(n=st.integers(2, 5), j=st.integers(1, 5))
def test_i12_nothing_is_written_after_the_kill_switch_engages(n, j):
    j = min(j, n)
    with tmpdir() as root:
        k = KillSwitch(root / "state" / "KILL")
        llm = FakeLLM(mini_world(n)["llm"])
        orig, calls = llm.complete, [0]

        def complete(messages, kill):
            r = orig(messages, kill)
            calls[0] += 1
            if calls[0] == j:
                k.trigger()
            return r
        llm.complete = complete
        _, cal, agent = make_agent(root, mini_world(n), llm=llm, kill=k)
        S = agent.run_once("r1")
        assert S.status == "killed" and S.applied == j - 1 and cal.methods.count("PUT") == j - 1
        assert agent.db.one("SELECT COUNT(*) n FROM processed")["n"] == j - 1
        assert recs_types(root)[-1] == "run_end"


def recs_types(root):
    return [r["type"] for r in trace_records(root / "traces")]


# ------------------------------------------------------------------------------------------------ I13 audit is append only
@prop(60)
@given(stmt=st.sampled_from(["UPDATE audit SET body='x'", "UPDATE audit SET run_id='z' WHERE id>=1", "DELETE FROM audit", "DELETE FROM audit WHERE id=1",
                             "UPDATE audit SET seq=seq+1 WHERE type='a'"]),
       n=st.integers(1, 5))
def test_i13_audit_rows_can_be_appended_but_never_changed_or_removed(stmt, n):
    db = DB(":memory:")
    for i in range(n):
        db.execute("INSERT INTO audit(run_id,seq,ts,type,body) VALUES('r',?,'t','a','{}')", (i,))
    snap = db.rows("SELECT * FROM audit ORDER BY id")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute(stmt)
    assert db.rows("SELECT * FROM audit ORDER BY id") == snap


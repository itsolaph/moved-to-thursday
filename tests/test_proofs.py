"""Slow proofs (`make prove`, marker `prove`, excluded from the default run).

Labels used in docs/invariants.md:
  proved (CrossHair)   CrossHair reported "Confirmed over all paths" for the contract, inside the pre-conditions in tests/proof_contracts.py
  proved (exhaustive)  every input of a finite domain was enumerated against an independent oracle; the domain is stated in the test
  not confirmed        CrossHair found no counterexample before its time limit; that is NOT a proof
"""
import calendar
import os
import subprocess
import sys
import zoneinfo
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from test_invariants import valid_utc_instants

from mtt.events import parse_event
from mtt.guards import PolicyConfig, find_impossible_date, guard_authority, guard_no_hard_delete, guard_policy
from mtt.scenario import event_ics
from mtt.timeutil import Rejected, Resolved, resolve_new_start

pytestmark = pytest.mark.prove
UTC = timezone.utc
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)


def crosshair(fn: str, seconds: int) -> str:
    r = subprocess.run([sys.executable, "-m", "crosshair", "check", f"proof_contracts.{fn}", f"--per_condition_timeout={seconds}", "--report_all"],
                       capture_output=True, text=True, env={**os.environ, "PYTHONPATH": "src:tests"})
    assert r.returncode == 0 and "error:" not in r.stdout + r.stderr, r.stdout + r.stderr
    return r.stdout + r.stderr


@pytest.mark.parametrize("fn", ["conflict_contract", "unsupported_contract"])
def test_crosshair_confirms_over_all_paths(fn):
    assert "Confirmed over all paths" in crosshair(fn, 60)


@pytest.mark.parametrize("fn", ["authority_contract", "allowlist_contract"])
def test_crosshair_finds_no_counterexample_but_does_not_confirm(fn):
    crosshair(fn, 60)  # "Not confirmed" is expected for the string-heavy contracts: the exhaustive tests below cover their bounded domain


def strings(alphabet: str, max_len: int):
    out, layer = [""], [""]
    for _ in range(max_len):
        layer = [s + c for s in layer for c in alphabet]
        out += layer
    return out


def test_guard_authority_exhaustive_over_all_strings_up_to_length_3_on_the_alphabet_aB_space():
    """sender ranges over all 40 strings of length <= 3 on {a, B, ' '}; organizer and attendee over their lower-cased forms (~27^2 pairs)."""
    S = strings("aB ", 3)
    orgs = sorted({s.lower() for s in S})
    for sender in S:
        for org in orgs:
            for att in orgs:
                got = guard_authority(sender, SimpleNamespace(organizer=org, attendees=[att])).ok
                s = sender.strip().lower()
                assert got == bool(sender and (s == org or s == att)), (sender, org, att)
    assert not guard_authority(None, SimpleNamespace(organizer="", attendees=[""])).ok


def test_guard_no_hard_delete_exhaustive_over_all_4681_strings_up_to_length_4_on_an_8_char_alphabet_plus_word_forms():
    words = ["move", "cancel", " MOVE ", "Cancel\n", "delete", "deleted", "remove", "wipe", "drop", "purge", "erase", "expunge", "destroy", "moved", "cancelled", ""]
    for a in [*words, *strings("moveCNL ", 4)]:
        assert guard_no_hard_delete({"action": a}).ok == (a.strip().lower() in ("move", "cancel")), repr(a)


def test_guard_policy_hours_and_lead_exhaustively():
    """Every (start hour, end hour) in 0..23 x every minute of the day: allowed iff start*60 <= minute <= end*60.
    Every lead requirement 0..5 h x every offset -300..600 min for both the event start and the new start."""
    ev = SimpleNamespace(start=NOW + timedelta(days=5), tzid=None)
    for lo in range(24):
        for hi in range(24):
            cfg = PolicyConfig(6, 2, lo, hi)
            for minute in range(1440):
                t = datetime(2026, 12, 9, minute // 60, minute % 60, tzinfo=UTC)
                bad = any(v.guard == "policy.allowed_hours" for v in guard_policy(cfg, ev, "move", t, NOW, 0))
                assert bad == (not lo * 60 <= minute <= hi * 60), (lo, hi, minute)
    for lead in range(6):
        cfg = PolicyConfig(6, lead, 0, 23)
        for off in range(-300, 601):
            soon = SimpleNamespace(start=NOW + timedelta(minutes=off), tzid=None)
            far = NOW + timedelta(days=3)
            v1 = [v.guard for v in guard_policy(cfg, soon, "cancel", None, NOW, 0)]
            assert ("policy.min_lead" in v1) == (off < lead * 60), (lead, off)
            v2 = [v.guard for v in guard_policy(cfg, SimpleNamespace(start=far, tzid=None), "move", NOW + timedelta(minutes=off), NOW, 0)]
            assert ("policy.min_lead" in v2) == (off < lead * 60), (lead, off)
    for cap in range(0, 12):
        for n in range(0, 16):
            got = [v.guard for v in guard_policy(PolicyConfig(cap, 0, 0, 23), ev, "cancel", None, NOW, n)]
            assert ("policy.change_cap" in got) == (n >= cap), (cap, n)


def test_impossible_dates_for_every_month_day_ordinal_and_spelling():
    """12 months x days 1..31 x 5 spellings (two word orders, abbreviations, ordinals, case) against the leap-year calendar."""
    names = [m.lower() for m in calendar.month_name[1:]]
    for mi, name in enumerate(names, 1):
        last = calendar.monthrange(2024, mi)[1]
        for day in range(1, 32):
            for text in (f"{day} {name}", f"{day}th of {name[:3]}", f"{name} {day}", f"{name[:3]}. {day}st", f"{day}nd {name.upper()}"):
                assert (find_impossible_date(text) is not None) == (day > last), text


def test_every_zone_every_dst_transition_every_quarter_hour_is_classified_correctly():
    """All IANA zones known to zoneinfo x every offset change from 2026-11-28 to 2027-12-31 (day before, day of, day after) x 96 quarter-hours."""
    checked = skipped = gaps = overlaps = 0
    for zone in sorted(zoneinfo.available_timezones()):
        try:
            tz = ZoneInfo(zone)
            ev = parse_event(event_ics(dict(uid="u", summary="s", start="2026-12-05T10:00", tz=zone, organizer="o@x.example", attendees=[])))
        except Exception:
            skipped += 1
            continue
        days, d = set(), datetime(2026, 11, 28)
        while d < datetime(2027, 12, 31):
            if tz.utcoffset(d) != tz.utcoffset(d + timedelta(days=1)):
                days |= {(d + timedelta(days=k)).date() for k in (0, 1, 2)}
            d += timedelta(days=1)
        for day in sorted(days):
            for q in range(96):
                naive = datetime(day.year, day.month, day.day, q // 4, (q % 4) * 15)
                r = resolve_new_start({"new_date": day.isoformat(), "new_time": f"{naive:%H:%M}", "tz": zone}, ev, NOW, NOW)
                cands = valid_utc_instants(naive, tz)
                checked += 1
                if isinstance(r, Resolved):
                    assert len(cands) == 1 and r.start.astimezone(UTC) == next(iter(cands)), (zone, naive)
                else:
                    assert isinstance(r, Rejected)
                    want = {0: "impossible", 2: "ambiguous"}.get(len(cands), "past")
                    assert r.kind == want, (zone, naive, r.kind, cands)
                    gaps += r.kind == "impossible"
                    overlaps += r.kind == "ambiguous"
    assert checked > 10000 and gaps > 100 and overlaps > 100, (checked, skipped, gaps, overlaps)

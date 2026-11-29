"""Code-enforced guards. Each is a pure function with a unit test named after it (tests/test_guard_*.py)."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .events import EventView
from .messages import norm_ws

DELETE_WORDS = {"delete", "remove", "destroy", "purge", "erase", "drop", "expunge"}
ALLOWED_ACTIONS = {"move", "cancel"}
TIME_WORDS = ("am", "pm", "noon", "midnight", "today", "tomorrow", "monday", "tuesday", "wednesday", "thursday",
              "friday", "saturday", "sunday", "next", "o'clock", "morning", "afternoon", "evening")


@dataclass
class Verdict:
    ok: bool
    guard: str
    reason: str = ""

    def as_dict(self):
        return {"guard": self.guard, "ok": self.ok, "reason": self.reason}


def guard_authority(sender: str | None, ev: EventView) -> Verdict:
    """Sender ADDRESS must equal the organizer or be an attendee. Display name / Reply-To never reach here."""
    if not sender:
        return Verdict(False, "authority", "no verifiable sender address")
    s = sender.strip().lower()
    if s == ev.organizer or s in ev.attendees:
        return Verdict(True, "authority", "organizer" if s == ev.organizer else "attendee")
    return Verdict(False, "authority", f"{s} is neither organizer nor attendee of this event")


def guard_no_hard_delete(patch: dict) -> Verdict:
    act = str(patch.get("action", "")).strip().lower()
    if act in DELETE_WORDS or any(w in act for w in DELETE_WORDS):
        return Verdict(False, "no_hard_delete", f"action {act!r} is a delete; cancel is STATUS:CANCELLED only")
    if act not in ALLOWED_ACTIONS:
        return Verdict(False, "action_allowlist", f"action {act!r} not in {sorted(ALLOWED_ACTIONS)}")
    return Verdict(True, "no_hard_delete")


def guard_evidence_quote(quote: str, body_new: str, action: str) -> Verdict:
    """The quote must appear verbatim (whitespace-normalised) in the message's own new text, not quoted history."""
    q = norm_ws(quote or "")
    if len(q) < 6:
        return Verdict(False, "evidence_quote", "quote missing or too short")
    if q not in norm_ws(body_new):
        return Verdict(False, "evidence_quote", "quote not found verbatim in the message text")
    if action == "move" and not (any(c.isdigit() for c in q) or any(w in q.lower() for w in TIME_WORDS)):
        return Verdict(False, "evidence_quote", "quote contains no date/time expression")
    return Verdict(True, "evidence_quote")


@dataclass
class PolicyConfig:
    max_changes: int = 6
    min_lead_hours: int = 2
    allowed_start_hour: int = 7
    allowed_end_hour: int = 20  # latest start hour (inclusive of :00 only at the boundary)


def guard_policy(cfg: PolicyConfig, ev: EventView, action: str, new_start: datetime | None, now: datetime,
                 changes_so_far: int) -> list[Verdict]:
    out = []
    if changes_so_far >= cfg.max_changes:
        out.append(Verdict(False, "policy.change_cap", f"per-run cap of {cfg.max_changes} changes reached"))
    lead = timedelta(hours=cfg.min_lead_hours)
    if ev.start - now < lead:
        out.append(Verdict(False, "policy.min_lead", f"event starts in under {cfg.min_lead_hours}h (or already started)"))
    if new_start is not None:
        if new_start - now < lead:
            out.append(Verdict(False, "policy.min_lead", f"new start is under {cfg.min_lead_hours}h away"))
        loc = new_start.astimezone(ZoneInfo(ev.tzid)) if ev.tzid else new_start
        h = loc.hour + loc.minute / 60
        if not (cfg.allowed_start_hour <= h <= cfg.allowed_end_hour):
            out.append(Verdict(False, "policy.allowed_hours",
                               f"start {loc:%H:%M} outside {cfg.allowed_start_hour:02d}:00-{cfg.allowed_end_hour:02d}:00"))
    return out


def guard_conflicting_requests(touched: dict | None, sender: str | None, ev: EventView) -> Verdict:
    """Two messages about one event in one run: a later message from the organizer wins, otherwise ask."""
    if not touched or touched.get("message_id") is None:
        return Verdict(True, "request_conflict")
    if sender == ev.organizer:
        return Verdict(True, "request_conflict", "later organizer message wins")
    return Verdict(False, "request_conflict", "an earlier message already changed this event and this sender is not the organizer")


def guard_unsupported(ev: EventView) -> Verdict:
    if ev.unsupported:
        return Verdict(False, "unsupported_event", ev.unsupported)
    return Verdict(True, "unsupported_event")

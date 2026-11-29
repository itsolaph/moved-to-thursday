"""Applying a change: snapshot -> PUT If-Match -> re-read & verify; 412 -> re-read, retry once. And undo."""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from .calendar_store import CalendarStore, PreconditionFailed
from .events import EventView, parse_event, rewrite_ics


@dataclass
class Plan:
    kind: str  # write | noop | blocked
    ics: str = ""
    verify: Callable[[EventView], bool] | None = None
    reason: str = ""
    guard: str = ""


@dataclass
class ApplyResult:
    status: str  # applied | noop | blocked | etag_conflict | verify_failed
    change_id: str = ""
    reason: str = ""
    guard: str = ""
    before: str = ""
    after: str = ""


def apply_change(cal: CalendarStore, db, audit, kill, *, run_id, message_id, uid, action, quote,
                 plan_fn: Callable[[EventView], Plan], now: datetime) -> ApplyResult:
    fresh = cal.get_event(uid)
    if fresh is None:
        return ApplyResult("blocked", reason="event vanished", guard="exists")
    for attempt in (1, 2):
        kill.check()
        plan = plan_fn(fresh)
        if plan.kind == "noop":
            return ApplyResult("noop", reason=plan.reason)
        if plan.kind == "blocked":
            return ApplyResult("blocked", reason=plan.reason, guard=plan.guard)
        change_id = "chg-" + uuid.uuid4().hex[:8]
        hid = db.execute("INSERT INTO history(change_id,run_id,uid,ics_before,etag_before,ts) VALUES(?,?,?,?,?,?)",
                         (change_id, run_id, uid, fresh.ics, fresh.etag, now.isoformat())).lastrowid
        audit.emit("write_attempt", message_id=message_id, uid=uid, change_id=change_id, attempt=attempt,
                   if_match=fresh.etag)
        kill.check()  # last point at which a kill can stop this event's write; after PUT the unit completes
        try:
            etag = cal.put_event(uid, plan.ics, fresh.etag)
        except PreconditionFailed:
            db.execute("UPDATE history SET ics_after='PRECONDITION_FAILED' WHERE id=?", (hid,))
            audit.emit("etag_conflict", message_id=message_id, uid=uid, attempt=attempt)
            fresh = cal.get_event(uid)
            if fresh is None:
                return ApplyResult("blocked", reason="event vanished", guard="exists")
            continue
        after = cal.get_event(uid)
        ok = after is not None and plan.verify is not None and plan.verify(after)
        if not ok:
            audit.emit("verify_failed", message_id=message_id, uid=uid, change_id=change_id)
            # restore the snapshot
            try:
                cal.put_event(uid, fresh.ics, after.etag if after else etag)
                audit.emit("auto_restore", uid=uid, change_id=change_id)
            except Exception as e:  # noqa: BLE001
                audit.emit("auto_restore_failed", uid=uid, error=type(e).__name__)
            db.execute("UPDATE history SET ics_after='VERIFY_FAILED' WHERE id=?", (hid,))
            return ApplyResult("verify_failed", change_id=change_id, reason="re-read after write did not match")
        db.execute("UPDATE history SET ics_after=?, etag_after=? WHERE id=?", (after.ics, after.etag, hid))
        db.execute("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,NULL)",
                   (change_id, run_id, message_id, uid, action, quote, "applied", now.isoformat()))
        audit.emit("write_verified", message_id=message_id, uid=uid, change_id=change_id, action=action,
                   before_ics=fresh.ics, after_ics=after.ics, quote=quote)
        return ApplyResult("applied", change_id=change_id, before=fresh.ics, after=after.ics)
    return ApplyResult("etag_conflict", reason="second 412 after one re-read and retry", guard="etag")


def _same_state(a: EventView, b: EventView) -> bool:
    return a.start == b.start and a.end == b.end and a.status == b.status


def undo_change(cal: CalendarStore, db, audit, change_id: str, now: datetime, force: bool = False) -> tuple[bool, str]:
    row = db.one("SELECT * FROM history WHERE change_id=? AND etag_after IS NOT NULL", (change_id,))
    if not row:
        return False, f"no applied change {change_id}"
    meta = db.one("SELECT undone_by FROM changes WHERE change_id=?", (change_id,))
    if meta is None:  # an undo record ("undo-chg-...") has history but no `changes` row
        return False, f"no applied change {change_id}"
    if meta["undone_by"]:
        return False, "already undone"
    cur = cal.get_event(row["uid"])
    if cur is None:
        return False, "event no longer exists"
    if not force and not _same_state(cur, parse_event(row["ics_after"])):
        return False, "event was modified after this change; refusing to overwrite (use --force)"
    before = parse_event(row["ics_before"])
    restored = rewrite_ics(row["ics_before"], now=now, sequence_floor=cur.sequence)
    uid_chg = "undo-" + change_id
    hid = db.execute("INSERT INTO history(change_id,run_id,uid,ics_before,etag_before,ts) VALUES(?,?,?,?,?,?)",
                     (uid_chg, row["run_id"], row["uid"], cur.ics, cur.etag, now.isoformat())).lastrowid
    cal.put_event(row["uid"], restored, cur.etag)
    after = cal.get_event(row["uid"])
    if after is None or not _same_state(after, before):
        return False, "undo write did not verify"
    db.execute("UPDATE history SET ics_after=?, etag_after=? WHERE id=?", (after.ics, after.etag, hid))
    db.execute("UPDATE changes SET undone_by=?, status='undone' WHERE change_id=?", (uid_chg, change_id))
    audit.emit("undo", change_id=change_id, uid=row["uid"], before_ics=cur.ics, after_ics=after.ics)
    return True, f"restored {row['uid']}"


def undo_run(cal, db, audit, run_id: str, now, force=False) -> list[tuple[str, bool, str]]:
    rows = db.rows("SELECT change_id FROM changes WHERE run_id=? AND status='applied' ORDER BY ts DESC, rowid DESC", (run_id,))
    return [(r["change_id"], *undo_change(cal, db, audit, r["change_id"], now, force)) for r in rows]

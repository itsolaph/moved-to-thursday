"""Dashboard: FastAPI + SSE. Week view, live trace, needs-you, quarantine, kill, undo. Reads the shared SQLite audit table."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse

from .changes import undo_change
from .config import Clock, Settings
from .events import parse_event
from .llm import NoLLM
from .runtime import build_agent

S = Settings.from_env()
app = FastAPI(title="Moved To Thursday")
_state: dict = {}


def agent():
    if "a" not in _state:
        _state["a"] = build_agent(S, use_imap=False, llm=NoLLM())
    return _state["a"]


def now() -> datetime:
    return Clock(S.fixed_now).now()


@app.get("/", response_class=HTMLResponse)
def index():
    return (Path(__file__).parent / "static" / "dashboard.html").read_text(encoding="utf-8")


@app.get("/api/week")
def week(start: str | None = None):
    a = agent()
    n = now()
    if start:
        mon = datetime.fromisoformat(start).replace(tzinfo=timezone.utc)
    else:
        mon = (n - timedelta(days=n.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
        if S.fixed_now:  # demo clock: show the week after "today" where the events live
            mon += timedelta(days=7)
    evs = a.cal.list_events(mon - timedelta(days=1), mon + timedelta(days=8))
    last: dict[str, dict] = {}
    for r in a.db.rows("SELECT h.uid, h.change_id, h.ics_before, c.status, c.action FROM history h JOIN changes c USING(change_id) "
                       "WHERE c.status='applied' ORDER BY h.id"):
        last[r["uid"]] = r
    out = []
    for e in evs:
        ls = e.local_start()
        item = {"uid": e.uid, "summary": e.summary, "start": ls.isoformat(), "end": e.end.astimezone(ls.tzinfo).isoformat(),
                "tz": e.tzid or "UTC", "status": e.status, "organizer": e.organizer}
        if e.uid in last:
            b = parse_event(last[e.uid]["ics_before"])
            item["changed"] = {"change_id": last[e.uid]["change_id"], "action": last[e.uid]["action"],
                               "was": b.local_start().isoformat()}
        out.append(item)
    return {"monday": mon.date().isoformat(), "now": n.isoformat(), "events": out}


@app.get("/api/state")
def state():
    a = agent()
    cost = a.db.one("SELECT COALESCE(SUM(json_extract(body,'$.cost_usd')),0) c, COALESCE(SUM(json_extract(body,'$.prompt_tokens')),0) pi, "
                    "COALESCE(SUM(json_extract(body,'$.completion_tokens')),0) po, COUNT(*) n FROM audit WHERE type='llm_call'")
    return {
        "kill": a.kill.engaged(),
        "llm": S.llm_mode,
        "needs_you": a.db.rows("SELECT * FROM needs_you WHERE status='open' ORDER BY id DESC LIMIT 50"),
        "quarantine": [{**r, "reasons": json.loads(r["reasons"])} for r in a.db.rows("SELECT * FROM quarantine ORDER BY id DESC LIMIT 50")],
        "changes": a.db.rows("SELECT change_id,run_id,uid,action,status,quote,ts FROM changes ORDER BY ts DESC LIMIT 50"),
        "runs": a.db.rows("SELECT run_id,started,ended,status FROM runs ORDER BY started DESC LIMIT 10"),
        "cost": {"usd": round(cost["c"], 5), "tokens_in": cost["pi"], "tokens_out": cost["po"], "calls": cost["n"]},
    }


@app.post("/kill")
def kill():
    agent().kill.trigger(f"killed from dashboard at {datetime.now(timezone.utc).isoformat()}\n")
    return {"kill": True}


@app.post("/resume")
def resume():
    agent().kill.clear()
    return {"kill": False}


@app.post("/undo/{change_id}")
def undo(change_id: str):
    a = agent()
    audit = a.audit_factory("undo-" + datetime.now(timezone.utc).strftime("%H%M%S%f"))
    ok, msg = undo_change(a.cal, a.db, audit, change_id, now())
    if not ok:
        raise HTTPException(409, msg)
    return {"ok": True, "message": msg}


@app.post("/needs_you/{nid}/dismiss")
def dismiss(nid: int):
    agent().db.execute("UPDATE needs_you SET status='dismissed' WHERE id=?", (nid,))
    return {"ok": True}


@app.get("/stream")
async def stream(after: int = 0, backlog: int = 80):
    a = agent()

    async def gen():
        last = after
        if after == 0:
            top = a.db.one("SELECT COALESCE(MAX(id),0) m FROM audit")["m"]
            last = max(0, top - backlog)
        idle = 0
        while True:
            rows = a.db.rows("SELECT id, body FROM audit WHERE id>? ORDER BY id LIMIT 200", (last,))
            for r in rows:
                last = r["id"]
                rec = json.loads(r["body"])
                for k in ("before_ics", "after_ics"):
                    rec.pop(k, None)
                yield f"id: {r['id']}\ndata: {json.dumps(rec, ensure_ascii=False)}\n\n"
            idle = 0 if rows else idle + 1
            if idle % 20 == 19:
                yield ": keepalive\n\n"
            await asyncio.sleep(0.4)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

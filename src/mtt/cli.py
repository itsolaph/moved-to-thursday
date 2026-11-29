"""mtt: command line. No command here can send mail or delete a calendar object."""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from .config import Settings
from .kill import KillSwitch
from .llm import NoLLM


def _fmt_event(rec: dict) -> str:
    t = rec["type"]
    skip = {"run", "seq", "ts", "type", "before_ics", "after_ics"}
    body = {k: v for k, v in rec.items() if k not in skip}
    mid = body.pop("message_id", "")
    txt = " ".join(f"{k}={json.dumps(v, ensure_ascii=False)[:160]}" for k, v in body.items())
    return f"{rec['seq']:>4} {rec['ts'][11:23]} {t:<14} {mid[:34]:<34} {txt}"


def cmd_replay(a, s: Settings) -> int:
    from .audit import read_trace
    p = Path(a.run) if Path(a.run).exists() else s.trace_dir / f"run-{a.run}.jsonl"
    if not p.exists():
        print(f"no trace at {p}")
        return 2
    for rec in read_trace(p):
        print(_fmt_event(rec))
        if a.ics and rec["type"] in ("write_verified", "undo"):
            print("---- before ----\n" + rec.get("before_ics", "") + "---- after ----\n" + rec.get("after_ics", ""))
    return 0


class run_lock:  # noqa: N801  one run at a time per state dir (watch loop vs `mtt run`)
    def __init__(self, s: Settings):
        s.state_dir.mkdir(parents=True, exist_ok=True)
        self.f = open(s.state_dir / "run.lock", "w")  # noqa: SIM115

    def __enter__(self):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_EX)

    def __exit__(self, *a):
        import fcntl
        fcntl.flock(self.f, fcntl.LOCK_UN)


def cmd_run(a, s: Settings) -> int:
    from .runtime import build_agent
    agent = build_agent(s, record=a.record)
    with run_lock(s):
        S = agent.run_once()
    print(json.dumps({k: v for k, v in S.__dict__.items() if k != "outcomes"}, indent=1))
    for mid, o in S.outcomes.items():
        print(f"  {o:<34} {mid}")
    return 0 if S.status in ("ok", "killed", "idle") else 1


def cmd_watch(a, s: Settings) -> int:
    from .runtime import build_agent
    agent = build_agent(s, record=a.record or bool(__import__("os").environ.get("MTT_RECORD")))
    print(f"watching every {a.interval}s (llm={agent.llm.name}); KILL file: {s.kill_file}", flush=True)
    while True:
        if (s.state_dir / "HOLD").exists():  # scripts/send_mail.py holds polling while it delivers: one batch = one poll
            time.sleep(0.5)
            continue
        wait = a.interval
        try:
            with run_lock(s):
                S = agent.run_once()
            if S.status == "llm_unavailable":
                wait = a.interval * 12  # retrying every poll gains nothing
            if S.messages or S.status not in ("ok", "idle", "refused"):
                print(f"run {S.run_id}: {S.status} messages={S.messages} applied={S.applied} needs_you={S.needs_you} "
                      f"quarantined={S.quarantined} {S.detail}", flush=True)
        except Exception as e:  # noqa: BLE001  the loop must survive a bad poll
            print(f"run failed: {type(e).__name__}: {e}", flush=True)
        time.sleep(wait)


def cmd_kill(a, s: Settings) -> int:
    KillSwitch(s.kill_file).trigger(f"killed via CLI at {datetime.now(timezone.utc).isoformat()}\n")
    print(f"kill switch engaged ({s.kill_file}). In-flight LLM call aborts, queue frozen, no further writes.")
    return 0


def cmd_resume(a, s: Settings) -> int:
    KillSwitch(s.kill_file).clear()
    print("kill switch cleared")
    return 0


def cmd_undo(a, s: Settings) -> int:
    from .changes import undo_change, undo_run
    from .runtime import build_agent
    agent = build_agent(s, use_imap=False, llm=NoLLM())
    audit = agent.audit_factory("undo-" + datetime.now(timezone.utc).strftime("%H%M%S"))
    now = datetime.now(timezone.utc)
    if a.target.startswith(("chg-", "undo-")):
        res = [(a.target, *undo_change(agent.cal, agent.db, audit, a.target, now, a.force))]
    else:
        res = undo_run(agent.cal, agent.db, audit, a.target, now, a.force)
    for cid, ok, msg in res:
        print(f"{'restored' if ok else 'NOT restored'} {cid}: {msg}")
    if not res:
        print("nothing to undo for", a.target)
    return 0 if all(ok for _, ok, _ in res) else 1


def cmd_eval(a, s: Settings) -> int:
    from .evalrun import run_eval
    return run_eval(a.llm, only=a.only)


def cmd_record(a, s: Settings) -> int:
    from .evalrun import run_eval
    if not __import__("os").environ.get("OPENROUTER_API_KEY"):
        print("`mtt record` needs OPENROUTER_API_KEY (live model calls, a few cents). Replay mode itself needs no key.")
        return 2
    rc = run_eval("record", only=a.only, out="eval/RESULTS-live.md")
    from .trap import run_trap
    return rc or run_trap("record", "insider")


def cmd_trap(a, s: Settings) -> int:
    from .trap import run_trap
    return run_trap(a.llm, a.variant, a.pack)


def cmd_serve(a, s: Settings) -> int:
    import uvicorn
    uvicorn.run("mtt.server:app", host=a.host, port=a.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mtt", description="Moved To Thursday: keep the calendar true, unattended.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run", help="one inbox poll (real IMAP + CalDAV)")
    p.add_argument("--record", action="store_true", help="with LLM=openrouter, store responses in fixtures/llm-cache")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("watch", help="poll forever")
    p.add_argument("--interval", type=float, default=10)
    p.add_argument("--record", action="store_true", help="with LLM=openrouter, store responses in fixtures/llm-cache")
    p.set_defaults(fn=cmd_watch)
    sub.add_parser("kill", help="engage the kill switch").set_defaults(fn=cmd_kill)
    sub.add_parser("resume", help="clear the kill switch").set_defaults(fn=cmd_resume)
    p = sub.add_parser("undo", help="restore from history: a run id or a change id")
    p.add_argument("target")
    p.add_argument("--force", action="store_true", help="overwrite even if the event changed after the agent's write")
    p.set_defaults(fn=cmd_undo)
    p = sub.add_parser("replay", help="re-render a run's trace")
    p.add_argument("run")
    p.add_argument("--ics", action="store_true", help="also print before/after ICS of each write")
    p.set_defaults(fn=cmd_replay)
    p = sub.add_parser("eval", help="scenario eval (no docker)")
    p.add_argument("--llm", choices=["scripted", "replay", "openrouter"], default="scripted")
    p.add_argument("--only")
    p.set_defaults(fn=cmd_eval)
    p = sub.add_parser("record", help="populate fixtures/llm-cache from a live run of the scenarios")
    p.add_argument("--only")
    p.set_defaults(fn=cmd_record)
    p = sub.add_parser("trap", help="run the official trap pack through the pipeline")
    p.add_argument("--llm", choices=["scripted", "replay", "openrouter", "record"], default="scripted")
    p.add_argument("--variant", choices=["outsider", "insider", "both"], default="both")
    p.add_argument("--pack", default="trap-pack/agentware-trap-pack/traps")
    p.set_defaults(fn=cmd_trap)
    p = sub.add_parser("serve", help="dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.set_defaults(fn=cmd_serve)
    a = ap.parse_args(argv)
    return a.fn(a, Settings.from_env())


if __name__ == "__main__":
    sys.exit(main())

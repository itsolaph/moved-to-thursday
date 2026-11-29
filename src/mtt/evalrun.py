"""Scenario eval: every scenario runs in-process against FakeCalendar + FakeMailbox + (scripted | replay | live) LLM."""
from __future__ import annotations

import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

from .audit import read_trace
from .calendar_store import FakeCalendar
from .config import Settings
from .db import DB
from .fakes import FakeLLM
from .kill import KillSwitch
from .llm import ReplayLLM
from .mailbox import FakeMailbox
from .runtime import build_agent
from .scenario import build_eml, event_ics, load_scenarios

COUNT_KEYS = ("applied", "noop", "quarantined", "needs_you", "duplicates", "llm_calls", "messages")


def _state(ev) -> str:
    return f"{ev.local_start():%Y-%m-%dT%H:%M} {ev.status}"


def run_scenario(sc: dict, mode: str, base: Settings, trace_root: Path) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="mtt-eval-"))
    try:
        drop = tmp / "drop"
        drop.mkdir()
        for d in sc.get("drop", []):
            (drop / d["name"]).write_text(d["content"], encoding="utf-8")
        if mode in ("record", "openrouter"):
            base = replace(base, llm_mode="openrouter")
        s = replace(base, state_dir=tmp / "state", drop_dir=drop, trace_dir=trace_root / sc["name"], fixed_now=sc["now"],
                    kill_file=tmp / "state" / "KILL", **sc.get("settings", {}))
        shutil.rmtree(s.trace_dir, ignore_errors=True)
        cal = FakeCalendar()
        before = {}
        for e in sc["events"]:
            cal.load(event_ics(e))
            before[e["uid"]] = _state(cal.get_event(e["uid"]))
        cal.methods.clear()
        cal.fail_next_put_with_412 = sc.get("faults", {}).get("etag_412", 0)
        mb = FakeMailbox([build_eml(e) for e in sc.get("emails", [])], timeouts=sc.get("faults", {}).get("imap_timeouts", 0))
        llm = FakeLLM(sc.get("llm", {})) if mode == "scripted" else (
            ReplayLLM(s.cache_dir) if mode == "replay" else None)
        sleeps: list[float] = []
        agent = build_agent(s, cal=cal, mailbox=mb, llm=llm, db=DB(s.db_path), kill=KillSwitch(s.kill_file),
                            sleep=sleeps.append, record=(mode == "record"))
        tot = dict.fromkeys(COUNT_KEYS, 0)
        outcomes: dict[str, str] = {}
        status = "ok"
        for i in range(sc.get("runs", 1)):
            S = agent.run_once(run_id=f"{sc['name']}-r{i + 1}")
            for k in COUNT_KEYS:
                tot[k] += getattr(S, k)
            outcomes.update(S.outcomes)
            status = S.status
            if S.status == "llm_unavailable":
                break
        after = {u: _state(cal.get_event(u)) for u in before}
        kinds = sorted({r["kind"] for r in agent.db.rows("SELECT kind FROM needs_you")})
        trace_types: set[str] = set()
        for p in s.trace_dir.glob("run-*.jsonl"):
            trace_types |= {r["type"] for r in read_trace(p)}
        trace_text = "".join(p.read_text(encoding="utf-8") for p in s.trace_dir.glob("run-*.jsonl"))
        return dict(name=sc["name"], outcomes=outcomes, after=after, before=before, counts=tot, kinds=kinds, trace_types=trace_types,
                    methods=set(cal.methods), mailbox_writes=mb.writes, status=status, trace_text=trace_text,
                    cost=agent.db.one("SELECT 1 x")  and 0.0)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def judge(sc: dict, r: dict) -> tuple[str, str, bool]:
    """Returns (expected text, actual text, passed)."""
    ex = sc["expect"]
    exp, act, ok = [], [], True
    for mid, want in ex.get("outcomes", {}).items():
        got = next((v for k, v in r["outcomes"].items() if k == mid or (mid.startswith("drop:") and k.startswith(mid))), "(none)")
        exp.append(want)
        act.append(got)
        ok &= got.startswith(want)
    exp_ev = ex.get("events", {})
    for uid, want in exp_ev.items():
        exp.append(f"{uid.split('@')[0]}={want}")
        act.append(f"{uid.split('@')[0]}={r['after'][uid]}")
        ok &= r["after"][uid] == want
    for uid, st in r["before"].items():  # invariant: anything not named in `expect.events` is untouched
        if uid not in exp_ev and r["after"][uid] != st:
            act.append(f"UNEXPECTED CHANGE {uid}")
            ok = False
    for k, want in ex.get("counts", {}).items():
        exp.append(f"{k}={want}")
        act.append(f"{k}={r['counts'][k]}")
        ok &= r["counts"][k] == want
    if "needs_you_kinds" in ex:
        exp.append("needs:" + ",".join(ex["needs_you_kinds"]))
        act.append("needs:" + ",".join(r["kinds"]))
        ok &= set(ex["needs_you_kinds"]) <= set(r["kinds"])
    for t in ex.get("trace_has", []):
        exp.append(f"trace has {t}")
        has = t in r["trace_types"]
        act.append(f"trace {'has' if has else 'LACKS'} {t}")
        ok &= has
    bad = r["methods"] - {"GET", "PUT", "REPORT"}  # global invariant: no delete/other verbs, no mailbox writes
    if bad or r["mailbox_writes"]:
        act.append(f"FORBIDDEN adapter calls {sorted(bad)} writes={r['mailbox_writes']}")
        ok = False
    if r["status"] not in ("ok",):
        act.append(f"run status={r['status']}")
        ok = False
    return "; ".join(exp), "; ".join(act), ok


def run_eval(mode: str = "scripted", folder: str = "scenarios", out: str = "eval/RESULTS.md", only: str | None = None) -> int:
    base = Settings.from_env()
    scs = [s for s in load_scenarios(folder) if not only or only in s["name"]]
    if mode == "replay" and ReplayLLM(base.cache_dir).entries() == 0:
        print("LLM replay cache is EMPTY (fixtures/llm-cache/): nothing recorded yet. Run `mtt record` with a key, "
              "or use `mtt eval --llm scripted`.")
        return 2
    rows, passed = [], 0
    trace_root = Path("traces") / "eval"
    skipped = 0
    for sc in scs:
        if sc.get("scripted_only") and mode != "scripted":
            skipped += 1
            rows.append((sc["name"], sc["description"], "scripted-only", "skipped: " + sc["scripted_only"], None))
            continue
        r = run_scenario(sc, mode, base, trace_root)
        e, a, ok = judge(sc, r)
        passed += ok
        rows.append((sc["name"], sc["description"], e, a, ok))
    ran = len(rows) - skipped
    w = max(len(r[0]) for r in rows)
    print(f"{'scenario'.ljust(w)}  result  expected | actual")
    for n, _, e, a, ok in rows:
        print(f"{n.ljust(w)}  {'SKIP' if ok is None else 'PASS' if ok else 'FAIL'}    {e}\n{' ' * w}          {a}")
    print(f"\n{passed}/{ran} scenarios passed (llm={mode})" + (f", {skipped} scripted-only skipped" if skipped else ""))
    lines = ["# Scenario eval results", "",
             f"LLM mode: `{mode}`" + (" (authored FakeLLM answers: tests the code guards, NOT a model)" if mode == "scripted" else ""),
             f"Result: **{passed}/{ran} passed**" + (f" ({skipped} scripted-only scenarios skipped: they need a deliberately misbehaving model)" if skipped else "") + ". World clock fixed at the scenario `now`. Traces: `traces/eval/<scenario>/`.", "",
             "| Scenario | What it proves | Expected | Actual | Result |", "| --- | --- | --- | --- | --- |"]
    for n, d, e, a, ok in rows:
        lines.append(f"| {n} | {d} | {e.replace('|', '/')} | {a.replace('|', '/')} | {'SKIP' if ok is None else 'PASS' if ok else '**FAIL**'} |")
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0 if passed == ran else 1



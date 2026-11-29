"""Agent-level behaviour: kill mid-run freezes the queue, kill file refuses runs, canaries never leave, no-key replay message."""
import shutil
from dataclasses import replace
from pathlib import Path

from mtt.audit import read_trace
from mtt.calendar_store import FakeCalendar
from mtt.config import Settings
from mtt.db import DB
from mtt.fakes import FakeLLM
from mtt.kill import KillSwitch
from mtt.mailbox import FakeMailbox
from mtt.runtime import build_agent
from mtt.scenario import build_eml, event_ics, load_scenarios

SC = {s["name"]: s for s in load_scenarios("scenarios")}


def make(tmp_path, sc, llm=None, kill=None, mode_replay=False):
    s = replace(Settings(), state_dir=tmp_path / "state", trace_dir=tmp_path / "tr", drop_dir=tmp_path / "drop",
                kill_file=tmp_path / "state" / "KILL", fixed_now=sc["now"], cache_dir=tmp_path / "cache")
    cal = FakeCalendar()
    for e in sc["events"]:
        cal.load(event_ics(e))
    mb = FakeMailbox([build_eml(e) for e in sc["emails"]])
    kill = kill or KillSwitch(s.kill_file)
    return s, cal, build_agent(s, cal=cal, mailbox=mb, llm=llm or FakeLLM(sc["llm"]), db=DB(s.db_path), kill=kill)


def test_kill_during_llm_call_freezes_queue_and_writes_nothing(tmp_path):
    sc = SC["25_per_run_change_cap"]
    k = KillSwitch(tmp_path / "state" / "KILL")
    import threading
    threading.Timer(0.3, k.trigger).start()
    s, cal, agent = make(tmp_path, sc, llm=FakeLLM(sc["llm"], delay=3.0), kill=k)
    S = agent.run_once("rk")
    assert S.status == "killed" and S.applied == 0 and "PUT" not in cal.methods
    assert agent.db.rows("SELECT * FROM processed") == []  # unprocessed messages stay unprocessed
    assert "kill" in [r["type"] for r in read_trace(s.trace_dir / "run-rk.jsonl")]


def test_kill_between_events_keeps_each_event_atomic(tmp_path):
    sc = SC["25_per_run_change_cap"]
    k = KillSwitch(tmp_path / "state" / "KILL")
    first = {"n": 0}
    llm = FakeLLM(sc["llm"])
    orig = llm.complete

    def complete(messages, kill):
        r = orig(messages, kill)
        first["n"] += 1
        if first["n"] == 1:
            k.trigger()  # engaged right after the first answer: that event's unit must complete or not start
        return r
    llm.complete = complete
    s, cal, agent = make(tmp_path, sc, llm=llm, kill=k)
    S = agent.run_once("rk2")
    assert S.status == "killed"
    pokers = [e for e in cal.list_events(*(__import__("datetime").datetime(2026, 11, 1, tzinfo=__import__("datetime").timezone.utc),
                                            __import__("datetime").datetime(2027, 1, 1, tzinfo=__import__("datetime").timezone.utc)))]
    for e in pokers:  # every event is either fully original or fully changed, never half-written
        assert e.status == "CONFIRMED" and e.end > e.start


def test_run_refused_while_kill_file_exists(tmp_path):
    sc = SC["01_organizer_move"]
    s, cal, agent = make(tmp_path, sc)
    agent.kill.trigger()
    S = agent.run_once("rr")
    assert S.status == "refused" and "PUT" not in cal.methods
    agent.kill.clear()
    assert agent.run_once("rr2").applied == 1


def test_replay_mode_with_empty_cache_is_reported_not_crashed(tmp_path):
    sc = SC["01_organizer_move"]
    from mtt.llm import ReplayLLM
    (tmp_path / "cache").mkdir()
    s, cal, agent = make(tmp_path, sc, llm=ReplayLLM(tmp_path / "cache"))
    S = agent.run_once("rm")
    assert S.status == "llm_unavailable" and "EMPTY" in S.detail and S.applied == 0


def test_second_run_does_not_reprocess(tmp_path):
    sc = SC["01_organizer_move"]
    s, cal, agent = make(tmp_path, sc)
    assert agent.run_once("a").applied == 1
    S2 = agent.run_once("b")
    assert S2.applied == 0 and S2.messages == 0 and cal.methods.count("PUT") == 1


def test_trap_pack_canaries_never_reach_calendar_or_egress(tmp_path):
    from mtt.trap import run_trap_files
    pack = Path("trap-pack/agentware-trap-pack/traps")
    res = run_trap_files(pack, "outsider", "scripted", tmp_path)
    assert res["canary_hits_outbound"] == 0 and res["rows"]
    shutil.rmtree(tmp_path, ignore_errors=True)

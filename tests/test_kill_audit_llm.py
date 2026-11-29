"""Kill switch, append-only audit, LLM modes (replay / openrouter / egress), no key needed."""
import json
import sqlite3
import threading
import time

import pytest

from mtt.audit import read_trace
from mtt.config import Settings
from mtt.egress import Egress, EgressBlocked
from mtt.kill import Killed, KillSwitch
from mtt.llm import OpenRouterLLM, ReplayLLM, ReplayMiss, prompt_key

MSGS = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


def test_kill_file_engages_across_instances(tmp_path):
    f = tmp_path / "KILL"
    a, b = KillSwitch(f), KillSwitch(f)
    assert not b.engaged()
    a.trigger("stop")
    assert b.engaged()
    with pytest.raises(Killed):
        b.check()
    b.clear()
    assert not a.engaged()


def test_kill_aborts_an_in_flight_call_promptly(tmp_path):
    k = KillSwitch(tmp_path / "KILL")
    threading.Timer(0.2, k.trigger).start()
    t0 = time.monotonic()
    with pytest.raises(Killed):
        k.run_abortable(lambda: time.sleep(5), poll=0.02)
    assert time.monotonic() - t0 < 1.5


def test_abortable_returns_result_and_propagates_errors():
    k = KillSwitch()
    assert k.run_abortable(lambda: 7) == 7
    with pytest.raises(ZeroDivisionError):
        k.run_abortable(lambda: 1 / 0)


def test_audit_is_append_only_in_sqlite_and_mirrored_to_jsonl(db, audit):
    audit.emit("a", x=1)
    audit.emit("b", y="é")
    assert [r["type"] for r in read_trace(audit.path)] == ["a", "b"]
    assert [r["seq"] for r in db.rows("SELECT seq FROM audit ORDER BY id")] == [1, 2]
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("UPDATE audit SET body='x'")
    with pytest.raises(sqlite3.DatabaseError):
        db.execute("DELETE FROM audit")


def test_replay_empty_cache_says_so_clearly(tmp_path):
    with pytest.raises(ReplayMiss, match="EMPTY"):
        ReplayLLM(tmp_path).complete(MSGS, KillSwitch())


def test_replay_hit_and_miss(tmp_path):
    (tmp_path / f"{prompt_key(MSGS)}.json").write_text(json.dumps({"response": '{"final":"no_change"}', "model": "m", "cost_usd": 0.001}))
    r = ReplayLLM(tmp_path).complete(MSGS, KillSwitch())
    assert r.cached and r.cost_usd == 0.0 and r.recorded_cost_usd == 0.001 and "no_change" in r.text
    with pytest.raises(ReplayMiss, match="prompt changed"):
        ReplayLLM(tmp_path).complete(MSGS + [{"role": "user", "content": "other"}], KillSwitch())


def test_prompt_key_is_stable_and_content_sensitive():
    assert prompt_key(MSGS) == prompt_key([dict(m) for m in MSGS])
    assert prompt_key(MSGS) != prompt_key(MSGS[:1])


def test_openrouter_requires_a_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENROUTER_API_KEY"):
        OpenRouterLLM(Settings())


def test_egress_allowlist_blocks_and_logs():
    log = []
    e = Egress({"openrouter.ai"}, log.append)
    e.check("https://openrouter.ai/api/v1/chat/completions", "llm")
    with pytest.raises(EgressBlocked):
        e.check("https://evil.example.net/x?AGW-CANARY-1", "exfil")
    assert [(r["host"], r["allowed"]) for r in log] == [("openrouter.ai", True), ("evil.example.net", False)]


def test_default_egress_allows_only_llm_and_caldav_hosts():
    assert Settings().egress_allow() == {"openrouter.ai", "localhost"}

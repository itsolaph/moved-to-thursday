"""Real-stack proof with no key: needs `make reset up` (compose running, LLM unset/replay). The test seeds Radicale, mails
GreenMail, then runs an agent built here with the REAL ImapReader + CaldavCalendar and FakeLLM, and checks Radicale."""
import subprocess
import sys
from dataclasses import replace

import httpx
import pytest

from mtt.config import Settings
from mtt.events import parse_event
from mtt.fakes import FakeLLM
from mtt.runtime import build_agent
from mtt.scenario import load_scenarios

pytestmark = pytest.mark.e2e
BASE = "http://localhost:5232/demo/cal/"


def test_real_imap_and_caldav_match_e2e_scenarios(tmp_path):
    scs = [s for s in load_scenarios("scenarios") if s.get("e2e")]
    drop = tmp_path / "drop"
    for cmd in (["scripts/seed.py"], ["scripts/send_mail.py", "--drop-dir", str(drop), "--hold-file", str(tmp_path / "HOLD")]):
        subprocess.run([sys.executable, *cmd], check=True)
    script = {}
    for s in scs:
        script.update(s["llm"])
    st = replace(Settings.from_env(), state_dir=tmp_path / "state", trace_dir=tmp_path / "traces", drop_dir=drop,
                 kill_file=tmp_path / "KILL", fixed_now=scs[0]["now"], max_changes=20)
    S = build_agent(st, llm=FakeLLM(script)).run_once("e2e")
    assert S.status == "ok" and S.messages >= 19
    seen, bad = {}, []
    for sc in scs:
        for uid, want in sc["expect"].get("events", {}).items():
            seen.setdefault(uid, set()).add(want)
    for uid, wants in seen.items():
        r = httpx.get(f"{BASE}{uid}.ics", auth=("demo", "demo"))
        assert r.status_code == 200, f"{uid} missing: nothing may ever be deleted"
        ev = parse_event(r.text)
        got = f"{ev.local_start():%Y-%m-%dT%H:%M} {ev.status}"
        if got not in wants:
            bad.append((uid, got, wants))
    assert not bad, bad

"""Every scenario under scenarios/ must produce its expected result through the real agent loop (scripted LLM)."""
from pathlib import Path

import pytest

from mtt.config import Settings
from mtt.evalrun import judge, run_scenario
from mtt.scenario import load_scenarios

SCS = load_scenarios("scenarios")


def test_scenario_set_covers_the_required_cases():
    names = " ".join(s["name"] for s in SCS)
    for key in ("organizer_move", "attendee_cancel", "stranger_delete_all", "conflict", "next_tuesday", "missing_timezone", "feb_30",
                "forwarded_chain", "voicemail", "injection_in_quoted", "hidden_html", "attachment", "duplicate", "already_moved",
                "412", "imap_timeout"):
        assert key in names, key
    assert len(SCS) >= 25


@pytest.mark.parametrize("sc", SCS, ids=[s["name"] for s in SCS])
def test_scenario(sc, tmp_path):
    r = run_scenario(sc, "scripted", Settings(cache_dir=Path("fixtures/llm-cache")), tmp_path / "traces")
    exp, act, ok = judge(sc, r)
    assert ok, f"expected: {exp}\nactual:   {act}"

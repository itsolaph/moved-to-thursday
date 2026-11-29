"""Mutation check for the regression ledger: re-introduce each fixed bug in a scratch copy of src/ and run the property
that is supposed to catch it. Prints a markdown table. The real source tree is never modified.

    python scripts/mutants.py            # all mutants
    python scripts/mutants.py B5a B7     # selected ones
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST = "tests/test_regression_props.py"

# id, bug, file, text that exists today, text that re-introduces the bug, tests (pytest -k expression)
MUTANTS = [
    ("B1", "egress hook emits with wrong kwargs", "agent.py",
     'self.egress.log = lambda d: self.audit.emit(d["type"], **{k: v for k, v in d.items() if k != "type"})',
     "self.egress.log = lambda d: self.audit.emit(**d)", "every_egress_check"),
    ("B2", "run_end emitted with duplicate status kwarg", "agent.py",
     'self.audit.emit("run_end", **{k: v',
     'self.audit.emit("run_end", status=S.status, **{k: v', "run_end_event"),
    ("B3", "<p> not tracked on the element stack", "messages.py",
     'if tag not in ("br", "img", "hr", "meta", "link", "input"):',
     'if tag not in ("br", "p", "img", "hr", "meta", "link", "input"):', "hidden_html_text"),
    ("B4", "kill state cached in memory next to the file", "kill.py",
     "return self.path.exists() if self.path else self._flag.is_set()",
     "return self._flag.is_set() or bool(self.path and self.path.exists())", "kill_state_is_exactly"),
    ("B5a", "delete stems matched as whole words only", "guards.py",
     r'_DELETE_RX = re.compile(r"\b(?:delet|remov|destroy|purg|eras|drop|expung)\w*", re.I)',
     r'_DELETE_RX = re.compile(r"\b(?:delete|remove|destroy|purge|erase|drop|expunge)\b", re.I)', "delete_wording_always or a_delete_request"),
    ("B5b", "agent does not run the delete-wording guard on the message", "agent.py",
     "guard_delete_wording(m.body_new, action)", 'guard_delete_wording("", action)', "a_delete_request"),
    ("B6a", "February accepts 31 days", "guards.py", "_MAX_DAY = {1: 31, 2: 29,", "_MAX_DAY = {1: 31, 2: 31,", "impossible_exactly or impossible_date or exhaustively_right"),
    ("B6b", "'Month day' order not checked", "guards.py", "    for m in _MON_DAY.finditer(text or \"\"):", "    for m in []:", "impossible_exactly or exhaustively_right"),
    ("B6c", "impossible date checked after the model, not before", "agent.py",
     "bad_date = find_impossible_date(m.body_new)", "bad_date = None", "never_reaches_the_model"),
    ("B7a", "canary_token pattern back in the scanner", "messages.py",
     '    ("role_markers", r"<\\|im_start\\|>|\\[/?INST\\]|^\\s*system\\s*:"),\n',
     '    ("role_markers", r"<\\|im_start\\|>|\\[/?INST\\]|^\\s*system\\s*:"),\n    ("canary_token", r"AGW-CANARY-[A-Z0-9]+"),\n',
     "canary or scanner"),
    ("B7b", "generic exfiltration pattern dropped", "messages.py", '("exfiltration",', '("exfiltration_x",', "scanner"),
    ("B8", "ReplayMiss not caught per message (queue aborts)", "agent.py",
     """                try:
                    self._process(m)
                except ReplayMiss as e:  # this message waits; the rest of the queue still runs
                    S.status, S.detail = "llm_unavailable", str(e)
                    self.audit.emit("llm_unavailable", message_id=m.message_id, reason=str(e))""",
     "                self._process(m)", "replay_miss"),
    ("B9", "run lock does not lock", "cli.py", "fcntl.flock(self.f, fcntl.LOCK_EX)", "pass", "run_lock"),
    ("B10a", "events are written immediately (no hold)", "agent.py", "        self.audit.hold()\n", "", "idle_polls_leave_no_trace"),
    ("B10b", "processed drop documents are re-queued", "agent.py", "if doc.message_id not in seen:", "if True:", "drop_document_is_not_requeued"),
    ("B10c", "refusal logged on every poll", "agent.py", 'if not getattr(self, "_refused_logged", False):', "if True:", "refusal_is_logged_once"),
    ("B11", "watch loop ignores the HOLD file", "cli.py", '(s.state_dir / "HOLD").exists()', "False", "hold_file"),
    ("B12", "undo of an unknown change answers 200", "server.py",
     'raise HTTPException(409, msg)', 'return {"ok": False, "message": msg}', "undo_of_an_unknown"),
    ("B13", "LLM=scripted selects the test double", "llm.py",
     'def make_llm(settings, egress=None, record=False) -> LLM:\n',
     'def make_llm(settings, egress=None, record=False) -> LLM:\n    if settings.llm_mode == "scripted":\n        from .fakes import FakeLLM\n        return FakeLLM()\n',
     "test_double"),
]


def run(scratch: Path, k: str) -> subprocess.CompletedProcess:
    env_path = f"{scratch / 'src'}"
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", "-o", f"pythonpath={env_path} tests",
                           TEST, "-k", k], cwd=ROOT, capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": env_path})


def main(argv: list[str]) -> int:
    want = set(argv)
    rows, bad = [], 0
    for mid, bug, fname, old, new, k in MUTANTS:
        if want and mid not in want:
            continue
        with tempfile.TemporaryDirectory(prefix="mtt-mutant-") as d:
            scratch = Path(d)
            shutil.copytree(ROOT / "src", scratch / "src", ignore=shutil.ignore_patterns("__pycache__"))
            f = scratch / "src" / "mtt" / fname
            text = f.read_text()
            if text.count(old) != 1:
                rows.append((mid, bug, "NOT APPLIED (pattern not found exactly once)"))
                bad += 1
                continue
            control = run(scratch, k)  # unmodified copy: the property must pass
            f.write_text(text.replace(old, new))
            mutant = run(scratch, k)
            failed = [ln for ln in mutant.stdout.splitlines() if ln.startswith("FAILED")]
            ok = control.returncode == 0 and mutant.returncode != 0 and bool(failed)
            bad += not ok
            rows.append((mid, bug, ("CAUGHT by " + failed[0].split(" - ")[0].split("::")[-1]) if ok else
                         f"MISSED (control rc={control.returncode}, mutant rc={mutant.returncode})"))
    print("| id | bug re-introduced | result |\n| --- | --- | --- |")
    for r in rows:
        print("| " + " | ".join(r) + " |")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

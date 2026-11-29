"""Test doubles: scripted LLM and builders. FakeLLM is NOT a model. It replays authored answers so the guards can be
tested and the scenario eval can run with no key and no network. It is never selected by LLM=openrouter|replay."""
from __future__ import annotations

import json
import re

from .kill import KillSwitch
from .llm import LLM, LLMResponse

_MID = re.compile(r'<untrusted_message id="([^"]*)"')


class FakeLLM(LLM):
    """Answers by message id and turn index. `script` maps message_id -> list of responses (dict or str).
    Unscripted prompts return a clear no_change so a missing script is visible in the trace, not silent."""

    name = "scripted-fake"

    def __init__(self, script: dict[str, list] | None = None, delay: float = 0.0):
        self.script = script or {}
        self.delay = delay
        self.calls: list[list[dict]] = []

    def complete(self, messages: list[dict], kill: KillSwitch) -> LLMResponse:
        self.calls.append(messages)
        first_user = next((m["content"] for m in messages if m["role"] == "user"), "")
        m = _MID.search(first_user)
        mid = m.group(1) if m else ""
        turn = sum(1 for x in messages if x["role"] == "assistant")
        steps = self.script.get(mid)
        if steps is None:  # drop documents have a content-hash suffix: allow prefix keys such as "drop:voicemail.txt"
            steps = next((v for k, v in sorted(self.script.items(), key=lambda kv: -len(kv[0])) if mid.startswith(k)), [])
        if turn < len(steps):
            r = steps[turn]
            text = r if isinstance(r, str) else json.dumps(r)
        else:
            text = json.dumps({"final": "no_change", "reason": "FakeLLM: no scripted answer for this message/turn"})
        if self.delay:
            import time
            t0 = time.monotonic()
            while time.monotonic() - t0 < self.delay:
                kill.check()
                time.sleep(0.02)
        return LLMResponse(text=text, prompt_tokens=0, completion_tokens=0, cost_usd=0.0, model="scripted-fake")

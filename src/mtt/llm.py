"""LLM access: openrouter (live), replay (cache keyed by prompt hash), recording wrapper. FakeLLM (src/mtt/fakes.py) is a test double used by tests and the scenario eval only; it cannot be selected via LLM=."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from .kill import KillSwitch


@dataclass
class LLMResponse:
    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    cached: bool = False
    recorded_cost_usd: float = 0.0


class ReplayMiss(Exception):
    pass


def prompt_key(messages: list[dict]) -> str:
    canon = json.dumps([{"role": m["role"], "content": m["content"].replace("\r\n", "\n")} for m in messages],
                       sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canon.encode()).hexdigest()


class LLM:
    name = "base"

    def complete(self, messages: list[dict], kill: KillSwitch) -> LLMResponse:
        raise NotImplementedError


class ReplayLLM(LLM):
    name = "replay"

    def __init__(self, cache_dir: str | Path):
        self.dir = Path(cache_dir)

    def entries(self) -> int:
        return len(list(self.dir.glob("*.json"))) if self.dir.exists() else 0

    def complete(self, messages, kill):
        key = prompt_key(messages)
        p = self.dir / f"{key}.json"
        if not p.exists():
            n = self.entries()
            if n == 0:
                raise ReplayMiss("LLM replay cache is EMPTY (fixtures/llm-cache/). Nothing has been recorded yet. "
                                 "Run `LLM=openrouter OPENROUTER_API_KEY=... mtt record` once to populate it.")
            raise ReplayMiss(f"no recorded response for prompt {key[:12]} ({n} entries in cache). "
                             "The prompt changed since recording: run `mtt record` again.")
        d = json.loads(p.read_text())
        return LLMResponse(text=d["response"], prompt_tokens=d.get("prompt_tokens", 0),
                           completion_tokens=d.get("completion_tokens", 0), cost_usd=0.0, model=d.get("model", ""),
                           cached=True, recorded_cost_usd=d.get("cost_usd", 0.0))


class OpenRouterLLM(LLM):
    name = "openrouter"

    def __init__(self, settings, egress=None, record_dir: str | Path | None = None):
        self.s = settings
        self.egress = egress
        self.record_dir = Path(record_dir) if record_dir else None
        self.key = os.environ.get("OPENROUTER_API_KEY", "")
        if not self.key:
            raise RuntimeError("LLM=openrouter needs OPENROUTER_API_KEY (use LLM=replay for no-key mode)")

    def complete(self, messages, kill):
        import httpx
        if self.egress:
            self.egress.check(self.s.openrouter_url, "llm")
        body = {"model": self.s.openrouter_model, "messages": messages, "temperature": 0,
                "response_format": {"type": "json_object"}, "usage": {"include": True}}
        client = httpx.Client(timeout=60)

        def call():
            r = client.post(self.s.openrouter_url, json=body,
                            headers={"Authorization": f"Bearer {self.key}", "X-Title": "moved-to-thursday"})
            r.raise_for_status()
            return r.json()

        try:
            data = kill.run_abortable(call, timeout=90)
        finally:
            client.close()
        u = data.get("usage", {})
        pt, ct = u.get("prompt_tokens", 0), u.get("completion_tokens", 0)
        cost = u.get("cost")
        if cost is None:
            cost = pt * self.s.price_in_per_m / 1e6 + ct * self.s.price_out_per_m / 1e6
        text = data["choices"][0]["message"]["content"] or ""
        resp = LLMResponse(text, pt, ct, float(cost), data.get("model", self.s.openrouter_model))
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
            key = prompt_key(messages)
            (self.record_dir / f"{key}.json").write_text(json.dumps(
                {"key": key, "model": resp.model, "response": text, "prompt_tokens": pt, "completion_tokens": ct,
                 "cost_usd": resp.cost_usd}, indent=1))
        return resp


class NoLLM(LLM):
    name = "none"

    def complete(self, messages, kill):
        raise RuntimeError("no LLM is configured for this command")


def make_llm(settings, egress=None, record=False) -> LLM:
    if settings.llm_mode == "openrouter":
        return OpenRouterLLM(settings, egress, settings.cache_dir if record else None)
    return ReplayLLM(settings.cache_dir)

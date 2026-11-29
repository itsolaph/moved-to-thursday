"""Tool dispatcher: the LLM may only call the allowlist. Anything else is rejected and audited."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from .events import EventView
from .messages import Incoming, wrap_untrusted

ALLOWED_TOOLS = ("read_message", "list_events", "get_event", "propose_change", "ask_human")


class ProposalArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uid: str
    patch: dict
    evidence_quote: str = ""


class AskArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str


@dataclass
class ToolOutcome:
    ok: bool
    data: Any = None
    error: str = ""
    terminal: Literal["proposal", "question", None] = None
    proposal: ProposalArgs | None = None
    question: str = ""


class Dispatcher:
    """Scoped to one message: list/get only expose events where the sender is organizer/attendee."""

    def __init__(self, msg: Incoming, visible: dict[str, EventView], audit, now: datetime):
        self.msg, self.visible, self.audit, self.now = msg, visible, audit, now
        self.rejected = 0

    def dispatch(self, name: str, args: dict | None, actor: str = "llm") -> ToolOutcome:
        args = args or {}
        if name not in ALLOWED_TOOLS:
            self.rejected += 1
            self.audit.emit("tool_rejected", message_id=self.msg.message_id, tool=str(name)[:60], actor=actor,
                            reason="not in tool allowlist")
            return ToolOutcome(False, error=f"tool {name!r} is not available. Allowed: {', '.join(ALLOWED_TOOLS)}")
        try:
            out = getattr(self, "_" + name)(args)
        except ValidationError as e:
            out = ToolOutcome(False, error=f"bad arguments: {e.errors()[0]['msg']}")
        except Exception as e:  # malformed args from the model must not crash the run
            out = ToolOutcome(False, error=f"bad arguments: {type(e).__name__}")
        self.audit.emit("tool_call", message_id=self.msg.message_id, tool=name, actor=actor,
                        args=args if name not in ("read_message",) else {}, ok=out.ok, error=out.error)
        return out

    def _read_message(self, args):
        return ToolOutcome(True, wrap_untrusted(self.msg))

    def _list_events(self, args):
        try:
            s = datetime.fromisoformat(str(args["start"])).replace(tzinfo=timezone.utc)
            e = datetime.fromisoformat(str(args["end"])).replace(tzinfo=timezone.utc)
        except Exception:
            s, e = self.now - timedelta(days=1), self.now + timedelta(days=60)
        e = min(e, s + timedelta(days=62))
        rows = [v.brief(self.msg.sender) for v in sorted(self.visible.values(), key=lambda v: (v.start, v.uid))
                if v.start < e and v.end > s]
        return ToolOutcome(True, rows)

    def _get_event(self, args):
        v = self.visible.get(str(args.get("uid", "")))
        if not v:
            return ToolOutcome(False, error="no such event for this sender")
        d = v.brief(self.msg.sender)
        d["location"] = v.location
        return ToolOutcome(True, d)

    def _propose_change(self, args):
        p = ProposalArgs(**args)
        return ToolOutcome(True, "proposal recorded; code will validate before anything is written",
                           terminal="proposal", proposal=p)

    def _ask_human(self, args):
        a = AskArgs(**args)
        return ToolOutcome(True, "question queued", terminal="question", question=a.question.strip()[:400])

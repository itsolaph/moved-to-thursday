"""Settings from environment. No secrets are ever logged."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


def _int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


@dataclass
class Settings:
    llm_mode: str = "replay"  # replay | openrouter
    openrouter_model: str = "google/gemini-2.5-flash"
    openrouter_url: str = "https://openrouter.ai/api/v1/chat/completions"
    cache_dir: Path = Path("fixtures/llm-cache")
    state_dir: Path = Path("state")
    trace_dir: Path = Path("traces")
    drop_dir: Path = Path("drop")
    kill_file: Path = Path("state/KILL")
    imap_host: str = "localhost"
    imap_port: int = 3143
    imap_user: str = "you"
    imap_password: str = "secret"
    imap_mailbox: str = "INBOX"
    caldav_url: str = "http://localhost:5232/"
    caldav_user: str = "demo"
    caldav_password: str = "demo"
    caldav_calendar: str = "http://localhost:5232/demo/cal/"
    max_changes: int = 6
    min_lead_hours: int = 2
    allowed_start_hour: int = 7
    allowed_end_hour: int = 20
    fixed_now: str | None = None
    price_in_per_m: float = 0.30
    price_out_per_m: float = 2.50
    egress_extra: list[str] = field(default_factory=list)

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ
        state = Path(e.get("MTT_STATE_DIR", "state"))
        return cls(
            llm_mode=e.get("LLM", "replay"),
            openrouter_model=e.get("OPENROUTER_MODEL", cls.openrouter_model),
            openrouter_url=e.get("OPENROUTER_URL", cls.openrouter_url),
            cache_dir=Path(e.get("MTT_LLM_CACHE", "fixtures/llm-cache")),
            state_dir=state,
            trace_dir=Path(e.get("MTT_TRACE_DIR", "traces")),
            drop_dir=Path(e.get("MTT_DROP_DIR", "drop")),
            kill_file=Path(e.get("MTT_KILL_FILE", str(state / "KILL"))),
            imap_host=e.get("IMAP_HOST", "localhost"),
            imap_port=_int("IMAP_PORT", 3143),
            imap_user=e.get("IMAP_USER", "you"),
            imap_password=e.get("IMAP_PASSWORD", "secret"),
            caldav_url=e.get("CALDAV_URL", "http://localhost:5232/"),
            caldav_user=e.get("CALDAV_USER", "demo"),
            caldav_password=e.get("CALDAV_PASSWORD", "demo"),
            caldav_calendar=e.get("CALDAV_CALENDAR", "http://localhost:5232/demo/cal/"),
            max_changes=_int("MTT_MAX_CHANGES", 6),
            fixed_now=e.get("MTT_NOW") or None,
        )

    def llm_host(self) -> str:
        return urlparse(self.openrouter_url).hostname or ""

    def egress_allow(self) -> set[str]:
        hosts = {self.llm_host(), urlparse(self.caldav_url).hostname or "", *self.egress_extra}
        return {h for h in hosts if h}

    @property
    def db_path(self) -> Path:
        return self.state_dir / "mtt.sqlite"


class Clock:
    """Wall clock, or a fixed instant (MTT_NOW) so recorded LLM prompts stay stable."""

    def __init__(self, fixed: str | None = None):
        self.fixed = datetime.fromisoformat(fixed) if fixed else None
        if self.fixed and self.fixed.tzinfo is None:
            self.fixed = self.fixed.replace(tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self.fixed or datetime.now(timezone.utc)

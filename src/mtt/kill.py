"""Kill switch: KILL file (shared across processes), in-process flag, abortable calls."""
from __future__ import annotations

import concurrent.futures as cf
import threading
import time
from pathlib import Path


class Killed(Exception):
    pass


class KillSwitch:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else None
        self._flag = threading.Event()

    def trigger(self, reason: str = "") -> None:
        self._flag.set()
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(reason or "killed\n")

    def engaged(self) -> bool:
        # the KILL file is the source of truth when there is one (shared across processes; `resume` removes it)
        return self.path.exists() if self.path else self._flag.is_set()

    def check(self) -> None:
        if self.engaged():
            raise Killed("kill switch engaged")

    def clear(self) -> None:
        self._flag.clear()
        if self.path and self.path.exists():
            self.path.unlink()

    def run_abortable(self, fn, poll: float = 0.05, timeout: float = 120.0):
        """Run fn in a worker thread; poll the switch. On kill the future is abandoned (result discarded)
        and Killed raised at once, so no later write can depend on it."""
        ex = cf.ThreadPoolExecutor(max_workers=1)
        fut = ex.submit(fn)
        t0 = time.monotonic()
        try:
            while True:
                try:
                    return fut.result(timeout=poll)
                except cf.TimeoutError:
                    if self.engaged():
                        fut.cancel()
                        raise Killed("kill switch engaged during LLM call") from None
                    if time.monotonic() - t0 > timeout:
                        raise TimeoutError("call timed out") from None
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

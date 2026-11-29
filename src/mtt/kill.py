"""Kill switch: KILL file (shared across processes), in-process flag, abortable calls."""
from __future__ import annotations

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
        """Run fn in a daemon worker thread; poll the switch. On kill the call is abandoned (result discarded) and Killed raised at
        once, so no later write can depend on it. A daemon thread, so an abandoned call (an HTTP request may run for up to its
        timeout) cannot hold the process open at exit."""
        box: dict = {}
        done = threading.Event()

        def work():
            try:
                box["result"] = fn()
            except BaseException as e:  # noqa: BLE001  re-raised in the caller
                box["error"] = e
            finally:
                done.set()

        threading.Thread(target=work, daemon=True).start()
        t0 = time.monotonic()
        while not done.wait(poll):
            if self.engaged():
                raise Killed("kill switch engaged during LLM call")
            if time.monotonic() - t0 > timeout:
                raise TimeoutError("call timed out")
        if "error" in box:
            raise box["error"]
        return box["result"]

"""Application-level egress allowlist. Every outbound HTTP host is checked and logged."""
from __future__ import annotations

from urllib.parse import urlparse


class EgressBlocked(Exception):
    pass


class Egress:
    def __init__(self, allow: set[str], log=None):
        self.allow = {a.lower() for a in allow}
        self.log = log  # callable(dict)

    def check(self, url: str, purpose: str = "") -> None:
        host = (urlparse(url).hostname or "").lower()
        ok = host in self.allow
        if self.log:
            self.log({"type": "egress", "host": host, "allowed": ok, "purpose": purpose})
        if not ok:
            raise EgressBlocked(f"egress to {host!r} blocked by allowlist")

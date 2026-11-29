"""Calendar adapters. The interface has get/list/put (If-Match) and NO delete: hard delete cannot be expressed."""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone

from .events import EventView, parse_event


class PreconditionFailed(Exception):
    """HTTP 412: the event changed since we read it."""


class CalendarStore(ABC):
    @abstractmethod
    def list_events(self, start: datetime, end: datetime) -> list[EventView]: ...

    @abstractmethod
    def get_event(self, uid: str) -> EventView | None: ...

    @abstractmethod
    def put_event(self, uid: str, ics: str, if_match: str) -> str:
        """Write with If-Match. Returns new ETag. Raises PreconditionFailed on 412."""


def _overlaps(ev: EventView, start: datetime, end: datetime) -> bool:
    return ev.start < end and ev.end > start


class FakeCalendar(CalendarStore):
    """In-process CalDAV stand-in with real ETag/If-Match semantics (used by eval and unit tests)."""

    def __init__(self):
        self._data: dict[str, tuple[str, int]] = {}
        self.methods: list[str] = []
        self.fail_next_put_with_412 = 0  # simulate a concurrent edit

    @staticmethod
    def _etag(ics: str, n: int) -> str:
        return '"' + hashlib.sha1(f"{n}:{ics}".encode()).hexdigest()[:16] + '"'

    def load(self, ics: str) -> None:
        uid = parse_event(ics).uid
        n = self._data.get(uid, ("", 0))[1] + 1
        self._data[uid] = (ics, n)

    def _view(self, uid) -> EventView:
        ics, n = self._data[uid]
        return parse_event(ics, etag=self._etag(ics, n))

    def list_events(self, start, end):
        self.methods.append("REPORT")
        return sorted((v for v in (self._view(u) for u in self._data) if _overlaps(v, start, end)),
                      key=lambda e: (e.start, e.uid))

    def get_event(self, uid):
        self.methods.append("GET")
        return self._view(uid) if uid in self._data else None

    def put_event(self, uid, ics, if_match):
        self.methods.append("PUT")
        if self.fail_next_put_with_412 > 0:
            self.fail_next_put_with_412 -= 1
            cur, n = self._data[uid]
            self._data[uid] = (cur.replace("END:VEVENT", "X-TOUCHED:concurrent edit\r\nEND:VEVENT"), n + 1)
        cur, n = self._data.get(uid, ("", 0))
        if uid in self._data and self._etag(cur, n) != if_match:
            raise PreconditionFailed(uid)
        self._data[uid] = (ics, n + 1)
        return self._etag(ics, n + 1)


class CaldavCalendar(CalendarStore):
    """Real CalDAV (Radicale) via the caldav library. Writes are PUT with If-Match; there is no DELETE path."""

    def __init__(self, url: str, user: str, password: str, calendar_url: str, egress=None):
        import caldav
        if egress:
            egress.check(url, "caldav")
        self.client = caldav.DAVClient(url=url, username=user, password=password)
        self.calendar_url = calendar_url.rstrip("/") + "/"
        self.cal = caldav.Calendar(client=self.client, url=self.calendar_url)

    def _get(self, href: str) -> EventView | None:
        r = self.client.request(href, "GET")
        if r.status == 404:
            return None
        etag = r.headers.get("ETag") or r.headers.get("etag") or ""
        return parse_event(r.raw.decode() if isinstance(r.raw, bytes) else r.raw, etag=etag)

    def _href(self, uid: str) -> str:
        return f"{self.calendar_url}{uid}.ics"

    def list_events(self, start, end):
        out = []
        for obj in self.cal.search(start=start, end=end, event=True, expand=False):
            href = str(obj.url)
            v = self._get(href if href.startswith("http") else self.calendar_url + href.rsplit("/", 1)[-1])
            if v:
                out.append(v)
        return sorted(out, key=lambda e: (e.start, e.uid))

    def get_event(self, uid):
        return self._get(self._href(uid))

    def put_event(self, uid, ics, if_match):
        hdr = {"Content-Type": "text/calendar; charset=utf-8"}
        hdr["If-Match"] = if_match
        r = self.client.request(self._href(uid), "PUT", ics.encode(), hdr)
        if r.status == 412:
            raise PreconditionFailed(uid)
        if r.status not in (200, 201, 204):
            raise RuntimeError(f"CalDAV PUT failed: HTTP {r.status}")
        return r.headers.get("ETag") or (self.get_event(uid).etag if self.get_event(uid) else "")

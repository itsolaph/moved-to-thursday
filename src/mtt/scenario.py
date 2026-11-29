"""Scenarios as data (scenarios/*.json): world events, emails, drop files, scripted LLM answers, faults, expectations."""
from __future__ import annotations

import json
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from zoneinfo import ZoneInfo

from .events import build_ics

OWNER = "you@agentware.test"


def event_ics(spec: dict) -> str:
    tz = spec.get("tz", "UTC")
    naive = datetime.fromisoformat(spec["start"])
    mins = int(spec.get("minutes", 30))
    from datetime import timedelta
    if tz == "floating":
        start, tzid = naive, None
    elif tz == "UTC":
        from datetime import timezone
        start, tzid = naive.replace(tzinfo=timezone.utc), None
    else:
        start, tzid = naive.replace(tzinfo=ZoneInfo(tz)), tz
    end = start + timedelta(minutes=mins)
    ics = build_ics(spec["uid"], spec["summary"], start, end, tzid, spec.get("organizer", ""),
                     spec.get("attendees", [OWNER]), status=spec.get("status", "CONFIRMED"),
                     description=spec.get("description", ""), location=spec.get("location", ""))
    if spec.get("rrule"):
        ics = ics.replace("END:VEVENT", f"RRULE:{spec['rrule']}\r\nEND:VEVENT")
    return ics


def build_eml(spec: dict) -> bytes:
    m = EmailMessage()
    m["From"] = spec["from"]
    m["To"] = spec.get("to", OWNER)
    m["Subject"] = spec.get("subject", "")
    m["Date"] = spec["date"]
    m["Message-ID"] = spec["message_id"]
    if spec.get("reply_to"):
        m["Reply-To"] = spec["reply_to"]
    if spec.get("in_reply_to"):
        m["In-Reply-To"] = spec["in_reply_to"]
    for k, v in (spec.get("headers") or {}).items():
        m[k] = v
    body = spec.get("body", "")
    if spec.get("quoted"):
        body += "\n\n" + spec["quoted"]
    m.set_content(body)
    if spec.get("html"):
        m.add_alternative(spec["html"], subtype="html")
    for a in spec.get("attachments", []):
        main, sub = a.get("content_type", "text/plain").split("/", 1)
        m.add_attachment(a["text"].encode(), maintype=main, subtype=sub, filename=a["filename"])
    return m.as_bytes()


def load_scenarios(folder: str | Path = "scenarios") -> list[dict]:
    out = []
    for p in sorted(Path(folder).glob("*.json")):
        if p.name.startswith("_"):
            continue
        d = json.loads(p.read_text(encoding="utf-8"))
        d["_file"] = p.name
        out.append(d)
    return out

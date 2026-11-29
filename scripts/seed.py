"""Seed Radicale with the demo week (the events of the e2e scenarios). Test-fixture tool, not part of the agent.
Usage: python scripts/seed.py [--url http://localhost:5232] [--all]"""
import argparse
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mtt.events import parse_event  # noqa: E402
from mtt.scenario import event_ics, load_scenarios  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://localhost:5232")
ap.add_argument("--user", default="demo")
ap.add_argument("--password", default="demo")
ap.add_argument("--all", action="store_true", help="every scenario's events, not just the e2e subset")
a = ap.parse_args()

auth = (a.user, a.password)
base = a.url.rstrip("/") + f"/{a.user}/cal/"
for _ in range(60):  # wait for Radicale
    try:
        httpx.get(a.url, timeout=2)
        break
    except httpx.HTTPError:
        time.sleep(1)
else:
    sys.exit("Radicale is not reachable at " + a.url)

mk = httpx.request("MKCOL", base, auth=auth, headers={"Content-Type": "application/xml"}, content=(
    '<?xml version="1.0"?><mkcol xmlns="DAV:" xmlns:C="urn:ietf:params:xml:ns:caldav"><set><prop>'
    '<resourcetype><collection/><C:calendar/></resourcetype><displayname>Demo</displayname>'
    '<C:supported-calendar-component-set><C:comp name="VEVENT"/></C:supported-calendar-component-set></prop></set></mkcol>'))
if mk.status_code not in (201, 405):
    sys.exit(f"MKCOL failed: HTTP {mk.status_code} {mk.text[:200]}")

events = {}
for sc in load_scenarios("scenarios"):
    if a.all or sc.get("e2e"):
        for e in sc["events"]:
            events[e["uid"]] = e
for uid, e in sorted(events.items()):
    ics = event_ics(e)
    parse_event(ics)  # fail early on a bad fixture
    r = httpx.put(f"{base}{uid}.ics", auth=auth, content=ics.encode(), headers={"Content-Type": "text/calendar; charset=utf-8"})
    if r.status_code not in (200, 201, 204):
        sys.exit(f"PUT {uid} failed: HTTP {r.status_code} {r.text[:200]}")
print(f"seeded {len(events)} events into {base}")

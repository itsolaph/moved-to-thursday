from datetime import datetime, timezone

import pytest

from mtt.audit import Audit
from mtt.db import DB
from mtt.events import parse_event
from mtt.scenario import event_ics

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
ORG, ATT, OWNER = "org@example.com", "att@example.com", "you@agentware.test"


def make_event(**kw):
    spec = dict(uid="evt-1@mtt.test", summary="Sync", start="2026-12-03T10:00", tz="Europe/London", minutes=30,
                organizer=ORG, attendees=[OWNER, ATT])
    spec.update(kw)
    return parse_event(event_ics(spec)), spec


@pytest.fixture
def ev():
    return make_event()[0]


@pytest.fixture
def db():
    return DB(":memory:")


@pytest.fixture
def audit(db, tmp_path):
    return Audit(db, "t1", tmp_path / "traces")

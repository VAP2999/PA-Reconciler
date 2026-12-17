from datetime import datetime, timedelta, timezone

import pytest

from app.models import Channel, PAStatus, StatusEvent
from app.reconciler import Reconciler
from app.store import Store

T0 = datetime(2027, 1, 4, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def rec(tmp_path):
    store = Store(str(tmp_path / "test.db"))
    yield Reconciler(store)
    store.close()


def ev(status, minutes, channel=Channel.FHIR, sid=None, pa="PA-1", confidence=1.0):
    return StatusEvent(pa_id=pa, channel=channel, source_event_id=sid or f"{channel.value}-{status.value}-{minutes}",
                       status=status, occurred_at=T0 + timedelta(minutes=minutes), confidence=confidence)


S = PAStatus

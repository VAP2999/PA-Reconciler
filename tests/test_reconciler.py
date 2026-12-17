import threading

from app.models import Channel, Outcome
from app.state_machine import is_transitively_closed
from tests.conftest import S, ev


def test_happy_path(rec):
    assert rec.apply(ev(S.SUBMITTED, 0)).outcome == Outcome.APPLIED
    assert rec.apply(ev(S.PENDED, 10)).outcome == Outcome.APPLIED
    r = rec.apply(ev(S.APPROVED, 20))
    assert r.outcome == Outcome.APPLIED and r.current_status == S.APPROVED and r.version == 3


def test_duplicate_is_a_noop(rec):
    rec.apply(ev(S.APPROVED, 0, sid="cr-1/_history/1"))
    r = rec.apply(ev(S.APPROVED, 0, sid="cr-1/_history/1"))
    assert r.outcome == Outcome.DUPLICATE and r.version == 1
    assert len(rec.get_audit("PA-1")) == 1


def test_late_older_event_cannot_overwrite_newer_state(rec):
    rec.apply(ev(S.APPROVED, 30))
    r = rec.apply(ev(S.PENDED, 10, channel=Channel.FAX))
    assert r.outcome == Outcome.STALE and r.current_status == S.APPROVED


def test_same_fact_from_two_channels_is_corroboration(rec):
    rec.apply(ev(S.DENIED, 15, channel=Channel.FHIR))
    r = rec.apply(ev(S.DENIED, 15, channel=Channel.FAX))
    assert r.outcome == Outcome.CORROBORATED and r.version == 1


def test_conflict_at_same_instant_goes_to_review(rec):
    rec.apply(ev(S.APPROVED, 15, channel=Channel.FHIR))
    r = rec.apply(ev(S.DENIED, 15, channel=Channel.PORTAL))
    assert r.outcome == Outcome.CONFLICT and r.current_status == S.APPROVED
    assert rec.review_queue()[0]["outcome"] == "conflict"


def test_regression_is_held_not_applied(rec):
    rec.apply(ev(S.APPROVED, 10))
    r = rec.apply(ev(S.PENDED, 20, channel=Channel.PORTAL))
    assert r.outcome == Outcome.INVALID_TRANSITION and r.current_status == S.APPROVED
    assert len(rec.review_queue()) == 1


def test_missing_middle_event_is_not_a_false_alarm(rec):
    # True path: denied -> submitted (appeal) -> approved. The 'submitted' event never arrives.
    rec.apply(ev(S.DENIED, 10))
    r = rec.apply(ev(S.APPROVED, 30))
    assert r.outcome == Outcome.APPLIED


def test_low_confidence_extraction_is_held(rec):
    rec.apply(ev(S.SUBMITTED, 0))
    r = rec.apply(ev(S.APPROVED, 10, channel=Channel.FAX, confidence=0.6))
    assert r.outcome == Outcome.NEEDS_REVIEW and r.current_status == S.SUBMITTED


def test_state_machine_is_transitively_closed():
    assert is_transitively_closed()


def test_concurrent_duplicates_apply_exactly_once(rec):
    results = []
    def worker():
        results.append(rec.apply(ev(S.APPROVED, 5, sid="same-event")).outcome)
    threads = [threading.Thread(target=worker) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(Outcome.APPLIED) == 1
    assert results.count(Outcome.DUPLICATE) == 15

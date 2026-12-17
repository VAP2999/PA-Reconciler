import pytest

from app.adapters.fax import FaxExtractionError, RuleExtractor, fax_to_event
from app.adapters.fhir import FHIRAdapterError, parse_claim_response
from app.models import Channel, PAStatus


def claim_response(decision="approved", version="1"):
    return {"resourceType": "ClaimResponse", "id": "cr-77", "meta": {"versionId": version},
            "request": {"reference": "Claim/PA-1001"}, "created": "2027-01-04T10:15:00+00:00",
            "decision": {"code": decision}}


def test_fhir_maps_decision_and_builds_versioned_idempotency_key():
    e = parse_claim_response(claim_response())
    assert (e.pa_id, e.status, e.channel) == ("PA-1001", PAStatus.APPROVED, Channel.FHIR)
    assert e.source_event_id == "cr-77/_history/1"
    assert parse_claim_response(claim_response(version="2")).source_event_id != e.source_event_id


def test_fhir_rejects_malformed_and_unknown_codes():
    with pytest.raises(FHIRAdapterError):
        parse_claim_response({"resourceType": "Patient"})
    with pytest.raises(FHIRAdapterError):
        parse_claim_response(claim_response(decision="maybe"))


CLEAR_FAX = """ACME HEALTH PLAN - PRIOR AUTHORIZATION DETERMINATION
Reference #: PA-1001
Decision Date: 2027-01-04 14:30
The request for adalimumab has been APPROVED for 12 months."""

AMBIGUOUS_FAX = """ACME HEALTH PLAN
Reference #: PA-1001
Decision Date: 2027-01-05
Prior request was denied. Upon review the request is now approved pending documentation."""


def test_clear_fax_extracts_with_full_confidence():
    x = RuleExtractor().extract(CLEAR_FAX)
    assert x.status == PAStatus.APPROVED and x.pa_reference == "PA-1001" and x.confidence == 1.0


def test_ambiguous_fax_is_flagged_not_guessed():
    x = RuleExtractor().extract(AMBIGUOUS_FAX)
    assert x.status is None and "status" in x.ambiguous_fields and x.confidence < 0.85


def test_same_fax_twice_has_same_idempotency_key_despite_whitespace():
    assert fax_to_event(CLEAR_FAX).source_event_id == fax_to_event(CLEAR_FAX.replace("\n", "\n  ")).source_event_id


def test_fax_without_reference_is_rejected():
    with pytest.raises(FaxExtractionError):
        fax_to_event("Your request was approved.")

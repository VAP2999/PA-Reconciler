"""Adapter for payer Prior Authorization API responses.

The input is a SIMPLIFIED ClaimResponse-shaped resource, inspired by the
Da Vinci Prior Authorization Support (PAS) guide. A production adapter would
map the guide's actual review-action codes and handle partial
(item-level) decisions; this one maps a single overall decision.
"""
from __future__ import annotations

from datetime import datetime

from app.models import Channel, PAStatus, StatusEvent

DECISION_MAP = {
    "approved": PAStatus.APPROVED,
    "denied": PAStatus.DENIED,
    "pended": PAStatus.PENDED,
    "cancelled": PAStatus.CANCELLED,
    "submitted": PAStatus.SUBMITTED,
}


class FHIRAdapterError(ValueError):
    pass


def parse_claim_response(resource: dict) -> StatusEvent:
    if resource.get("resourceType") != "ClaimResponse":
        raise FHIRAdapterError("expected resourceType ClaimResponse")
    try:
        resource_id = resource["id"]
        version = resource.get("meta", {}).get("versionId", "1")
        pa_ref = resource["request"]["reference"]  # e.g. "Claim/PA-1001"
        decision = resource["decision"]["code"]
        created = datetime.fromisoformat(resource["created"])
    except (KeyError, TypeError, ValueError) as exc:
        raise FHIRAdapterError(f"malformed ClaimResponse: {exc}") from exc

    if decision not in DECISION_MAP:
        raise FHIRAdapterError(f"unknown decision code {decision!r}")

    return StatusEvent(
        pa_id=pa_ref.split("/", 1)[-1],
        channel=Channel.FHIR,
        # Resource id + version: a re-delivered response is a duplicate,
        # while a new version of the same resource is a new event.
        source_event_id=f"{resource_id}/_history/{version}",
        status=DECISION_MAP[decision],
        occurred_at=created,
    )

"""Core types: PA statuses, channels, and the normalized status event."""
from __future__ import annotations

import enum
from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class PAStatus(str, enum.Enum):
    SUBMITTED = "submitted"
    PENDED = "pended"          # payer needs more information
    APPROVED = "approved"
    DENIED = "denied"
    CANCELLED = "cancelled"


class Channel(str, enum.Enum):
    FHIR = "fhir"      # payer Prior Authorization API (structured)
    FAX = "fax"        # OCR'd fax, status extracted by a model or rules
    PORTAL = "portal"  # payer portal check
    MANUAL = "manual"  # entered by a pharmacy technician


class Outcome(str, enum.Enum):
    APPLIED = "applied"                  # status changed
    DUPLICATE = "duplicate"              # same event seen before; no-op
    CORROBORATED = "corroborated"        # same fact from another channel / refresh
    STALE = "stale"                      # older than current state; recorded, not applied
    NEEDS_REVIEW = "needs_review"        # low-confidence extraction; held for a human
    INVALID_TRANSITION = "invalid_transition"  # regression (e.g. approved -> pended); held
    CONFLICT = "conflict"                # same timestamp, different status; held


class StatusEvent(BaseModel):
    """One status observation for one prior authorization, from any channel."""

    pa_id: str = Field(min_length=1)
    channel: Channel
    source_event_id: str = Field(min_length=1, description="Unique per channel; used for idempotency")
    status: PAStatus
    occurred_at: datetime = Field(description="When the payer made the decision (payer clock)")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    ambiguous_fields: list[str] = Field(default_factory=list)

    @field_validator("occurred_at")
    @classmethod
    def must_be_timezone_aware(cls, v: datetime) -> datetime:
        if v.tzinfo is None:
            raise ValueError("occurred_at must be timezone-aware")
        return v


class ApplyResult(BaseModel):
    outcome: Outcome
    pa_id: str
    current_status: PAStatus | None
    version: int
    reason: str

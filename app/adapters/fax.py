"""Adapter for faxed payer decisions (already OCR'd to text).

Two extractors share one Pydantic contract (FaxExtraction):
- RuleExtractor: deterministic, no API key needed; used in tests and demos.
- LLMExtractor: Claude with schema-first prompting. Its output must validate
  against FaxExtraction or the fax goes to human review. Model output is never
  trusted just because it parsed.

Uncertain fields are reported in `ambiguous_fields` and lower the confidence,
so the reconciler holds the event for review instead of guessing.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone

from pydantic import BaseModel, Field, ValidationError

from app.models import Channel, PAStatus, StatusEvent


class FaxExtraction(BaseModel):
    pa_reference: str | None = None
    status: PAStatus | None = None
    decision_date: datetime | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    ambiguous_fields: list[str] = Field(default_factory=list)


class FaxExtractionError(ValueError):
    pass


STATUS_PATTERNS = {
    PAStatus.APPROVED: r"\b(approved|authorized|certified)\b",
    PAStatus.DENIED: r"\b(denied|not\s+authorized|not\s+certified)\b",
    PAStatus.PENDED: r"\b(pended|pending|additional\s+information\s+(is\s+)?(required|requested))\b",
    PAStatus.CANCELLED: r"\b(cancelled|canceled|withdrawn)\b",
}
REF_PATTERN = r"(?:PA|Auth(?:orization)?|Reference)\s*(?:#|No\.?|Number)?\s*[:\-]?\s*(PA-\d+)"
DATE_PATTERN = r"(?:Decision|Determination)\s+Date\s*[:\-]?\s*(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?)"


class RuleExtractor:
    def extract(self, text: str) -> FaxExtraction:
        ambiguous: list[str] = []
        ref = re.search(REF_PATTERN, text, re.IGNORECASE)
        hits = {s for s, p in STATUS_PATTERNS.items() if re.search(p, text, re.IGNORECASE)}
        date = re.search(DATE_PATTERN, text, re.IGNORECASE)

        status = None
        if len(hits) == 1:
            status = hits.pop()
        else:
            ambiguous.append("status")
        if not ref:
            ambiguous.append("pa_reference")
        decision_date = None
        if date:
            decision_date = datetime.fromisoformat(date.group(1).replace(" ", "T")).replace(tzinfo=timezone.utc)
        else:
            ambiguous.append("decision_date")

        confidence = max(0.0, 1.0 - 0.4 * len(ambiguous))
        return FaxExtraction(pa_reference=ref.group(1).upper() if ref else None, status=status,
                             decision_date=decision_date, confidence=confidence,
                             ambiguous_fields=ambiguous)


class LLMExtractor:
    """Claude-based extractor. Requires ANTHROPIC_API_KEY. Falls back to
    returning a zero-confidence extraction if the output fails validation."""

    SYSTEM = (
        "You extract prior authorization decisions from faxed payer letters. "
        "Respond with ONLY a JSON object with keys: pa_reference (string like PA-123 or null), "
        "status (one of submitted, pended, approved, denied, cancelled, or null), "
        "decision_date (ISO 8601 with timezone, or null), confidence (0 to 1), "
        "ambiguous_fields (list of field names you are unsure about). "
        "Never guess: if a field is unclear, set it to null and list it in ambiguous_fields."
    )

    def __init__(self, model: str | None = None) -> None:
        import anthropic  # imported lazily so tests don't need the SDK

        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")

    def extract(self, text: str) -> FaxExtraction:
        msg = self.client.messages.create(
            model=self.model, max_tokens=500, system=self.SYSTEM,
            messages=[{"role": "user", "content": text}],
        )
        raw = "".join(b.text for b in msg.content if b.type == "text").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw).strip()
        try:
            return FaxExtraction.model_validate(json.loads(raw))
        except (json.JSONDecodeError, ValidationError):
            return FaxExtraction(confidence=0.0, ambiguous_fields=["unparseable_model_output"])


def fax_to_event(text: str, extractor=None) -> StatusEvent:
    """Turn fax text into a StatusEvent. Raises FaxExtractionError if the fax
    cannot be tied to a PA at all (nothing to reconcile against)."""
    extraction = (extractor or RuleExtractor()).extract(text)
    if extraction.pa_reference is None:
        raise FaxExtractionError("no PA reference found; route fax to manual triage")
    # Content hash = idempotency key: the same fax received twice is one event.
    digest = hashlib.sha256(" ".join(text.split()).encode()).hexdigest()[:32]
    return StatusEvent(
        pa_id=extraction.pa_reference,
        channel=Channel.FAX,
        source_event_id=f"fax-{digest}",
        # Unreadable status still needs a value; confidence keeps it out of state.
        status=extraction.status or PAStatus.PENDED,
        occurred_at=extraction.decision_date or datetime.now(timezone.utc),
        confidence=extraction.confidence,
        ambiguous_fields=extraction.ambiguous_fields,
    )

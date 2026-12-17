"""HTTP API. Run: uvicorn app.api:app --reload"""
from __future__ import annotations

import os
from datetime import datetime

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from app.adapters.fax import FaxExtractionError, fax_to_event
from app.adapters.fhir import FHIRAdapterError, parse_claim_response
from app.models import ApplyResult, Channel, PAStatus, StatusEvent
from app.reconciler import Reconciler
from app.store import Store


class FaxIn(BaseModel):
    text: str = Field(min_length=1)


class ManualIn(BaseModel):
    pa_id: str
    entry_id: str
    status: PAStatus
    occurred_at: datetime


def create_app(db_path: str | None = None) -> FastAPI:
    store = Store(db_path or os.environ.get("PA_DB", "pa.db"))
    rec = Reconciler(store, float(os.environ.get("PA_CONFIDENCE_THRESHOLD", "0.85")))
    app = FastAPI(title="PA Status Reconciler")

    @app.post("/events/fhir", response_model=ApplyResult)
    def ingest_fhir(resource: dict):
        try:
            return rec.apply(parse_claim_response(resource))
        except FHIRAdapterError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/events/fax", response_model=ApplyResult)
    def ingest_fax(body: FaxIn):
        try:
            return rec.apply(fax_to_event(body.text))
        except FaxExtractionError as exc:
            raise HTTPException(422, str(exc))

    @app.post("/events/manual", response_model=ApplyResult)
    def ingest_manual(body: ManualIn):
        return rec.apply(StatusEvent(pa_id=body.pa_id, channel=Channel.MANUAL,
                                     source_event_id=body.entry_id, status=body.status,
                                     occurred_at=body.occurred_at))

    @app.get("/pa/{pa_id}")
    def get_pa(pa_id: str):
        state = rec.get_state(pa_id)
        if not state:
            raise HTTPException(404, "unknown PA")
        return state

    @app.get("/pa/{pa_id}/audit")
    def get_audit(pa_id: str):
        return rec.get_audit(pa_id)

    @app.get("/review-queue")
    def get_review_queue():
        return rec.review_queue()

    return app


app = create_app()

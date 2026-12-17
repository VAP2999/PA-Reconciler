"""Scripted walkthrough of one PA receiving messy updates from three channels.
Usage: python -m scripts.demo"""
import json
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.api import create_app

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
client = TestClient(create_app(str(Path(tempfile.mkdtemp()) / "demo.db")))


def step(title, method, path, body=None):
    r = client.post(path, json=body) if method == "POST" else client.get(path)
    out = r.json()
    print(f"\n> {title}")
    if isinstance(out, dict) and "outcome" in out:
        print(f"  outcome={out['outcome']:<18} status={out['current_status']:<9} reason: {out['reason']}")
    else:
        print("  " + json.dumps(out, indent=2, default=str).replace("\n", "\n  "))


fhir = lambda name: json.loads((SAMPLES / name).read_text())
fax = lambda name: {"text": (SAMPLES / name).read_text()}

print("PA-1001: one prior authorization, three channels, events arriving out of order")
step("Payer API: approved (14:30) arrives FIRST", "POST", "/events/fhir", fhir("fhir_approved.json"))
step("Fax: 'additional info required' from 09:00 arrives late", "POST", "/events/fax", fax("fax_info_request.txt"))
step("Payer API: the 09:00 pended response is re-delivered", "POST", "/events/fhir", fhir("fhir_pended.json"))
step("Same response delivered again (network retry)", "POST", "/events/fhir", fhir("fhir_pended.json"))
step("Fax with contradictory wording", "POST", "/events/fax", fax("fax_ambiguous.txt"))
step("Technician enters 'pended' at 15:00, after approval", "POST", "/events/manual",
     {"pa_id": "PA-1001", "entry_id": "tech-88", "status": "pended", "occurred_at": "2027-01-04T15:00:00+00:00"})
step("Current state", "GET", "/pa/PA-1001")
step("Review queue (what a human needs to look at)", "GET", "/review-queue")

from fastapi.testclient import TestClient

from app.api import create_app
from tests.test_adapters import AMBIGUOUS_FAX, CLEAR_FAX, claim_response


def test_end_to_end(tmp_path):
    client = TestClient(create_app(str(tmp_path / "api.db")))
    pended = claim_response(decision="pended") | {"created": "2027-01-04T09:00:00+00:00", "id": "cr-1"}
    assert client.post("/events/fhir", json=pended).json()["outcome"] == "applied"
    assert client.post("/events/fax", json={"text": CLEAR_FAX}).json()["outcome"] == "applied"
    assert client.post("/events/fax", json={"text": CLEAR_FAX}).json()["outcome"] == "duplicate"
    assert client.post("/events/fax", json={"text": AMBIGUOUS_FAX}).json()["outcome"] == "needs_review"
    assert client.get("/pa/PA-1001").json()["status"] == "approved"
    assert len(client.get("/review-queue").json()) == 1
    assert [a["outcome"] for a in client.get("/pa/PA-1001/audit").json()] == ["applied", "applied", "needs_review"]
    assert client.post("/events/fhir", json={"resourceType": "Patient"}).status_code == 422

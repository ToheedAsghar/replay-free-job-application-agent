"""Mock ATS tests — FastAPI TestClient: form render, field types, full-submit path.

The full-submit POST is the only Submit-click path in the project (real domains
are fill-only). No network, no browser — TestClient only.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from mock_ats.app import app

client = TestClient(app)

VALID_DATA = {
    "full_name": "Jordan Example",
    "email": "jordan.example@example.com",
    "phone": "(555) 123-4567",
    "city": "Springfield",
    "work_authorization": "Yes",
    "why_this_role": "I want to build reliable automation.",
}
RESUME_FILE = {"resume": ("resume.pdf", b"%PDF-1.4 mock resume content", "application/pdf")}


@pytest.fixture(autouse=True)
def clear_submissions():
    app.state.submissions = []
    yield
    app.state.submissions = []


def test_form_renders():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "<form" in resp.text
    assert 'method="post"' in resp.text
    assert 'enctype="multipart/form-data"' in resp.text


def test_expected_field_types_present():
    html = client.get("/").text
    assert 'name="full_name"' in html and 'type="text"' in html
    assert 'name="email"' in html and 'type="email"' in html
    assert 'name="phone"' in html and 'type="tel"' in html
    assert 'name="city"' in html and 'type="text"' in html
    assert 'name="resume"' in html and 'type="file"' in html
    assert 'name="work_authorization"' in html and 'type="radio"' in html
    assert 'name="why_this_role"' in html and "<textarea" in html


def test_valid_submit_returns_received_signal():
    resp = client.post("/", data=VALID_DATA, files=RESUME_FILE)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "received"
    # the submission is recorded, not just acknowledged
    assert len(app.state.submissions) == 1
    recorded = app.state.submissions[0]
    assert recorded["full_name"] == "Jordan Example"
    assert recorded["email"] == "jordan.example@example.com"
    assert recorded["work_authorization"] == "Yes"


def test_incomplete_submit_is_rejected():
    # full_name only — email, phone, city, resume, and both questions missing
    resp = client.post("/", data={"full_name": "Jordan Example"})
    assert resp.status_code == 422
    body = resp.json()
    assert body["status"] == "rejected"
    for missing in ("email", "phone", "city", "resume", "work_authorization", "why_this_role"):
        assert missing in body["missing"]
    # nothing recorded on rejection
    assert app.state.submissions == []

"""Mock ATS tests — FastAPI TestClient: form render, field types, full-submit path.

The full-submit POST is the only Submit-click path in the project (real domains
are fill-only). No network, no browser — TestClient only.
"""

from __future__ import annotations

import re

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
    # .clear() requires app.state.submissions to already exist — module-level init
    app.state.submissions.clear()
    yield
    app.state.submissions.clear()


def _tags(html: str) -> list[str]:
    """Individual HTML tags, so attribute assertions stay within one element."""
    return re.findall(r"<[^>]+>", html)


def test_form_renders():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "<form" in resp.text
    assert 'method="post"' in resp.text
    assert 'enctype="multipart/form-data"' in resp.text


def test_expected_field_types_present():
    tags = _tags(client.get("/").text)

    def has_tag(*attrs: str) -> bool:
        return any(all(attr in tag for attr in attrs) for tag in tags)

    # each pair must appear on the SAME tag — not merely somewhere in the document
    assert has_tag('name="full_name"', 'type="text"')
    assert has_tag('name="email"', 'type="email"')
    assert has_tag('name="phone"', 'type="tel"')
    assert has_tag('name="city"', 'type="text"')
    assert has_tag('name="resume"', 'type="file"')
    assert has_tag('name="work_authorization"', 'type="radio"')
    assert has_tag('name="why_this_role"', "<textarea")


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


def test_whitespace_only_value_is_rejected():
    # every field present, but why_this_role is whitespace — must not count as complete
    resp = client.post("/", data={**VALID_DATA, "why_this_role": "   "}, files=RESUME_FILE)
    assert resp.status_code == 422
    body = resp.json()
    assert body["status"] == "rejected"
    assert "why_this_role" in body["missing"]
    assert app.state.submissions == []


def test_empty_resume_filename_is_rejected():
    # browser can submit a file input with no file chosen → empty filename part
    files = {"resume": ("", b"", "application/pdf")}
    resp = client.post("/", data=VALID_DATA, files=files)
    assert resp.status_code == 422
    body = resp.json()
    assert body["status"] == "rejected"
    assert "resume" in body["missing"]
    assert app.state.submissions == []

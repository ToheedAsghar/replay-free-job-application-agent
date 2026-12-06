"""Snapshot tests — form-scoped a11y snapshot as compact JSON (NOT the full page).

The snapshot is what gets sent to the LLM: boilerplate must never ride along.
"""

from __future__ import annotations

import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jobagent.browser.session import BrowserSession
from jobagent.browser.snapshot import take_snapshot

PAGE_HTML = """<!doctype html>
<html>
<head><title>Snapshot Page</title></head>
<body>
<nav>Global navigation boilerplate that must never appear in a form snapshot</nav>
<main>
  <h1>Apply to Software Engineer</h1>
  <p>Long marketing copy about the company mission and culture that would waste tokens if snapshotted.
     We are a fast-growing team solving hard problems at scale with modern tooling, collaborative
     workflows, competitive benefits, remote-friendly policies, and an unwavering commitment to
     accessibility, diversity, and continuous improvement across every layer of the organization.</p>
  <form>
    <label for="email">Email address</label>
    <input id="email" name="email" type="email" required>
    <label for="auth">Work authorization</label>
    <select id="auth" name="auth" required><option>Yes</option><option>No</option></select>
    <textarea id="why" name="why" placeholder="Why this role?"></textarea>
    <button type="button" id="save">Save draft</button>
    <button type="submit" id="final">Submit application</button>
  </form>
</main>
<footer>© 2026 ACME Corp — footer boilerplate text that bloats full-page snapshots</footer>
</body>
</html>
"""


@pytest.fixture
def session(tmp_path: Path):
    (tmp_path / "index.html").write_text(PAGE_HTML, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = BrowserSession(expected_domain="127.0.0.1")
    session.start()
    session.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html")
    yield session
    session.close()
    server.shutdown()


def test_snapshot_captures_form_fields_with_labels_and_options(session) -> None:
    snap = take_snapshot(session.page)
    fields = {f["id"]: f for f in snap["fields"]}
    assert fields["email"]["label"] == "Email address"
    assert fields["email"]["required"] is True
    assert fields["auth"]["options"] == ["Yes", "No"]
    assert fields["why"]["label"] == "Why this role?"  # from placeholder when no label


def test_snapshot_lists_buttons(session) -> None:
    snap = take_snapshot(session.page)
    texts = [b["text"] for b in snap["buttons"]]
    assert "Save draft" in texts
    assert "Submit application" in texts


def test_snapshot_excludes_page_boilerplate(session) -> None:
    text = json.dumps(take_snapshot(session.page))
    assert "ACME Corp" not in text
    assert "Global navigation" not in text
    assert "marketing copy" not in text


def test_snapshot_is_compact_not_full_page(session) -> None:
    snap = take_snapshot(session.page)
    serialized = json.dumps(snap)
    full_page = session.page.content()
    assert len(serialized) < len(full_page) / 2  # form-scoped, not a page dump
    assert len(serialized) < 2000


def test_snapshot_via_session_matches_free_function(session) -> None:
    assert session.snapshot() == take_snapshot(session.page)


def test_snapshot_excludes_hidden_and_submit_inputs(session) -> None:
    session.page.set_content(
        """
        <form>
          <input type="hidden" name="csrf" value="secret-token-abc123">
          <label for="email2">Email</label>
          <input id="email2" name="email2" type="email">
          <input type="submit" value="Ship it">
        </form>
        """
    )
    snap = take_snapshot(session.page)
    types = [f["type"] for f in snap["fields"] if f["tag"] == "input"]
    assert "hidden" not in types
    assert "submit" not in types
    assert "secret-token-abc123" not in json.dumps(snap)
    assert "Ship it" in [b["text"] for b in snap["buttons"]]  # submit lives in buttons only


def test_snapshot_captures_implicit_wrapped_labels(session) -> None:
    session.page.set_content('<form><label>Phone number<input id="phone" name="phone"></label></form>')
    snap = take_snapshot(session.page)
    fields = {f["id"]: f for f in snap["fields"]}
    assert fields["phone"]["label"] == "Phone number"


def test_snapshot_captures_fieldset_legend_for_grouped_fields(tmp_path: Path) -> None:
    """Radio groups in a fieldset must expose the question text (legend), not just Yes/No labels."""
    page_html = """<!doctype html>
<html><body>
<form>
  <fieldset>
    <legend>Are you authorized to work in the United States?</legend>
    <label><input type="radio" name="work_authorization" value="Yes" required> Yes</label>
    <label><input type="radio" name="work_authorization" value="No"> No</label>
  </fieldset>
</form>
</body></html>
"""
    (tmp_path / "index.html").write_text(page_html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = BrowserSession(expected_domain="127.0.0.1")
    session.start()
    try:
        session.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html")
        snap = session.snapshot()
    finally:
        session.close()
        server.shutdown()
    radios = [f for f in snap["fields"] if f.get("name") == "work_authorization"]
    assert len(radios) == 2
    assert all(f.get("legend") == "Are you authorized to work in the United States?" for f in radios)
    # the option labels stay available too
    assert {f["label"] for f in radios} == {"Yes", "No"}
    # raw option values are exposed so the agent can map label → value (real forms use value="1")
    assert {f.get("value") for f in radios} == {"Yes", "No"}


def test_snapshot_reads_aria_required_and_exposes_role(tmp_path: Path) -> None:
    """Greenhouse marks required via aria-required; custom dropdowns are role=combobox."""
    page_html = """<!doctype html><html><body><form>
      <label for="email">Email</label>
      <input id="email" name="email" type="text" aria-required="true">
      <label for="nick">Nickname</label>
      <input id="nick" name="nick" type="text">
      <input id="q1" role="combobox" aria-haspopup="list" aria-required="true" type="text">
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page_html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = BrowserSession(expected_domain="127.0.0.1")
    session.start()
    try:
        session.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html")
        snap = session.snapshot()
    finally:
        session.close()
        server.shutdown()
    by_id = {f["id"]: f for f in snap["fields"]}
    assert by_id["email"]["required"] is True  # aria-required only
    assert by_id["nick"]["required"] is False
    assert by_id["q1"]["required"] is True
    assert by_id["q1"].get("role") == "combobox"


def test_snapshot_marks_a_combobox_that_is_not_rendered_as_hidden(tmp_path: Path) -> None:
    """Phase 5: the phone widget's country search box is a role=combobox the user never sees."""
    page_html = """<!doctype html><html><body><form>
      <label for="state">State</label>
      <input id="state" role="combobox" aria-required="true" type="text">
      <div style="display:none"><input id="iti" type="search" role="combobox"></div>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page_html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = BrowserSession(expected_domain="127.0.0.1")
    session.start()
    try:
        session.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html")
        snap = session.snapshot()
    finally:
        session.close()
        server.shutdown()
    by_id = {f["id"]: f for f in snap["fields"]}
    assert by_id["iti"].get("hidden") is True
    assert "hidden" not in by_id["state"]

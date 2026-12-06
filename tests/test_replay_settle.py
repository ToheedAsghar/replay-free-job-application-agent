"""Replay on a page that re-renders after load (found on a real Greenhouse form at Checkpoint F).

A client app can finish starting up after the load event and wipe what was typed. Replay settles
before filling, and holds before its final read-back: a field the page cleared is re-filled once
from the same value (no model call), and a field that will not stay filled fails honestly.
The assertions read the page AFTER replay returns: `result.ok` alone could pass on a form that
empties itself a moment later.
"""

from __future__ import annotations

import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jobagent.browser.session import BrowserSession
from jobagent.config import TEST_PROFILE_PATH, load_profile, profile_fingerprint
from jobagent.recorder import PlaybookBuilder, PlaybookStore
from jobagent.replay import FreeTextTemplates, ReplayExecutor

FAMILY = "settle-test"
FORM = """<!doctype html><html><body><form>
  <label for="full_name">Full name</label><input id="full_name" name="full_name" aria-required="true">
</form><script>{script}</script></body></html>"""
WIPE = "document.querySelectorAll('input').forEach(i => { i.value = ''; })"
PAGES = {
    # startup ends with a slow request, 0.4 s after load
    "startup.html": f"fetch('/slow.json').then(() => {WIPE});",
    # no network at all: the page is quiet, and resets once, 100 ms after the FIRST fill it receives (the settle
    # wait cannot see this). Keyed to the fill, not the clock, so a slow machine cannot make it flaky.
    "quiet_then_reset.html": (
        "let wiped = false;"
        "document.addEventListener('input', () => { if (!wiped) { wiped = true; setTimeout(() => {"
        f"{WIPE}"
        "}, 100); } });"
    ),
    # keeps clearing the field: it can never stay filled
    "keeps_wiping.html": f"setInterval(() => {WIPE}, 100);",
}


@pytest.fixture
def site(tmp_path: Path):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path / "site"), **kwargs)

        def do_GET(self):  # noqa: N802 — http.server's naming
            if self.path.startswith("/slow.json"):
                time.sleep(0.4)
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                return
            super().do_GET()

        def log_message(self, *_args):
            pass

    (tmp_path / "site").mkdir()
    for name, script in PAGES.items():
        (tmp_path / "site" / name).write_text(FORM.format(script=script), encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def _replay(tmp_path: Path, url: str):
    profile = load_profile(TEST_PROFILE_PATH)
    builder = PlaybookBuilder(FAMILY, profile_fingerprint(profile))
    builder.record_success(
        field="Full name",
        action="fill_text",
        value="Jordan Example",
        selector='[id="full_name"]',
        selector_type="css",
        verified=True,
    )
    store = PlaybookStore(root=tmp_path / "store")
    store.save(builder.build())
    session = BrowserSession(expected_domain="127.0.0.1")
    session.start()
    executor = ReplayExecutor(
        session=session,
        store=store,
        templates=FreeTextTemplates(profile["templates"]),
        profile=profile,
        context={"role": "Engineer", "company": "Acme"},
    )
    return session, executor.run(url, family=FAMILY)


def test_a_late_startup_does_not_wipe_the_replayed_fields(tmp_path: Path, site: str) -> None:
    session, result = _replay(tmp_path, f"{site}/startup.html")
    try:
        assert result.ok, result.failed
        session.page.wait_for_timeout(800)
        assert session.page.input_value("#full_name") == "Jordan Example"  # still there after replay returned
    finally:
        session.close()


def test_a_reset_after_the_page_went_quiet_is_caught_and_refilled_once(tmp_path: Path, site: str, caplog) -> None:
    session, result = _replay(tmp_path, f"{site}/quiet_then_reset.html")
    try:
        assert result.ok, result.failed
        session.page.wait_for_timeout(800)
        assert session.page.input_value("#full_name") == "Jordan Example"
        assert "re-filled 'Full name'" in caplog.text
    finally:
        session.close()


def test_a_field_the_page_keeps_clearing_fails_honestly(tmp_path: Path, site: str) -> None:
    session, result = _replay(tmp_path, f"{site}/keeps_wiping.html")
    try:
        assert not result.ok
        assert any(entry.startswith("Full name: final read-back failed") for entry in result.failed)
    finally:
        session.close()

"""Browser session tests — headless chromium, hard Submit block, V8 domain check, break hook.

Local pages only; no real sites, no external network.
"""

from __future__ import annotations

import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jobagent.browser.session import BrowserSession, SubmitBlockedError
from jobagent.validation.retry import RunLimitExceeded

PAGE_HTML = """<!doctype html>
<html>
<head><title>Test ATS</title></head>
<body>
<nav>Global navigation boilerplate that must never appear in a form snapshot</nav>
<form onsubmit="event.preventDefault(); window.__submitted = true;">
  <label for="email">Email address</label>
  <input id="email" name="email" type="email">
  <label for="auth">Work authorization</label>
  <select id="auth" name="auth"><option>Yes</option><option>No</option></select>
  <button type="button" id="save" onclick="window.__saved = true;">Save draft</button>
  <button type="submit" id="final">Submit application</button>
</form>
<footer>© 2026 ACME Corp — footer boilerplate text that bloats full-page snapshots</footer>
</body>
</html>
"""


@pytest.fixture
def local_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(PAGE_HTML, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


@pytest.fixture
def sessions():
    started: list[BrowserSession] = []

    def make(**kwargs) -> BrowserSession:
        session = BrowserSession(**kwargs)
        session.start()
        started.append(session)
        return session

    yield make
    for session in started:
        session.close()


def test_session_starts_headless_and_loads_a_local_page(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1")
    session.goto(local_url)
    assert session.page.title() == "Test ATS"


def test_domain_check_passes_on_expected_domain(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1")
    session.goto(local_url)
    session.check_domain()  # must not raise


def test_domain_check_stops_run_off_the_expected_domain(sessions, local_url) -> None:
    session = sessions(expected_domain="boards.greenhouse.io")
    with pytest.raises(RunLimitExceeded) as excinfo:
        session.goto(local_url)
    assert excinfo.value.check == "domain check"


def test_hard_submit_block_rejects_submit_click_in_real_mode(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)
    with pytest.raises(SubmitBlockedError) as excinfo:
        session.click("#final")
    assert "submit" in str(excinfo.value).lower()
    assert session.page.evaluate("() => window.__submitted === true") is False


def test_submit_allowed_on_mock_full_submit_path(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=True)
    session.goto(local_url)
    session.click("#final")
    assert session.page.evaluate("() => window.__submitted === true") is True


def test_non_submit_buttons_are_clickable_in_real_mode(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)
    session.click("#save")
    assert session.page.evaluate("() => window.__saved === true") is True


def test_break_hook_runs_after_navigation(sessions, local_url) -> None:
    seen = {}

    def break_hook(page) -> None:
        seen["url"] = page.url
        page.evaluate("() => { document.getElementById('email').id = 'email-broken'; }")

    session = sessions(expected_domain="127.0.0.1", break_hook=break_hook)
    session.goto(local_url)
    assert seen["url"] == local_url
    assert session.page.locator("#email-broken").count() == 1


def test_screenshot_writes_a_png(sessions, local_url, tmp_path: Path) -> None:
    session = sessions(expected_domain="127.0.0.1")
    session.goto(local_url)
    shot = tmp_path / "shot.png"
    session.screenshot(shot)
    assert shot.is_file() and shot.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_wait_for_selector_returns_when_present(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1")
    session.goto(local_url)
    session.wait_for_selector("#email")

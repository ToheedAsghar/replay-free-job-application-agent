"""Browser session tests — headless chromium, hard Submit block, V8 domain check, break hook.

Local pages only; no real sites, no external network.
"""

from __future__ import annotations

import threading
import time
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


# --- Hard Submit block bypass cases (review finding 1) -----------------------------------------


def test_submit_block_catches_nested_child_target(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)
    session.page.set_content(
        '<form onsubmit="event.preventDefault(); window.__submitted = true;">'
        '<button type="submit" id="final"><span id="inner">Submit application</span></button></form>'
    )
    with pytest.raises(SubmitBlockedError):
        session.click("#inner")  # child of the submit button
    assert session.page.evaluate("() => window.__submitted === true") is False


def test_submit_block_catches_valueless_submit_input(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)
    session.page.set_content(
        '<form onsubmit="event.preventDefault(); window.__submitted = true;"><input type="submit" id="bare"></form>'
    )
    with pytest.raises(SubmitBlockedError):
        session.click("#bare")  # UA default label is "Submit"


def test_submit_block_catches_role_button_with_submit_text(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)
    session.page.set_content(
        '<form onsubmit="event.preventDefault(); window.__submitted = true;">'
        '<a role="button" id="rl" href="#">Apply now</a></form>'
    )
    with pytest.raises(SubmitBlockedError):
        session.click("#rl")


def test_role_button_with_ordinary_text_is_still_clickable(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)
    session.page.set_content('<div role="button" id="cancel" onclick="window.__clicked = true;">Cancel</div>')
    session.click("#cancel")
    assert session.page.evaluate("() => window.__clicked === true") is True


def test_submit_block_reads_image_alt_and_aria_label_over_icon_text(sessions, local_url) -> None:
    session = sessions(expected_domain="127.0.0.1", allow_submit=False)
    session.goto(local_url)

    session.page.set_content(
        '<form onsubmit="event.preventDefault(); window.__submitted = true;">'
        '<input type="image" alt="Submit" id="img"></form>'
    )
    with pytest.raises(SubmitBlockedError):
        session.click("#img")

    session.page.set_content(
        '<form onsubmit="event.preventDefault(); window.__submitted = true;">'
        '<button id="icon" aria-label="Submit">→</button></form>'
    )
    with pytest.raises(SubmitBlockedError):
        session.click("#icon")  # icon text must not short-circuit the aria-label


# --- Navigation ordering (review finding 2) ----------------------------------------------------


def test_goto_blocks_off_domain_url_before_any_navigation(sessions) -> None:
    session = sessions(expected_domain="boards.greenhouse.io")
    with pytest.raises(RunLimitExceeded) as excinfo:
        session.goto("http://127.0.0.1:1/never-fetched")
    assert excinfo.value.check == "domain check"
    assert session.page.url == "about:blank"  # no network I/O happened


def test_click_rechecks_domain_after_every_click(sessions, local_url, monkeypatch) -> None:
    session = sessions(expected_domain="127.0.0.1")
    session.goto(local_url)
    checks = []
    monkeypatch.setattr(session, "check_domain", lambda: checks.append(session.page.url))
    session.click("#save")
    assert checks  # domain re-verified after the click


# --- Resource cleanup and API nits (review findings 4–5) ---------------------------------------


def test_context_manager_starts_and_closes() -> None:
    with BrowserSession(expected_domain="127.0.0.1") as session:
        assert session.page is not None
    assert session._page is None and session._browser is None and session._playwright is None


def test_page_before_start_raises() -> None:
    session = BrowserSession(expected_domain="127.0.0.1")
    with pytest.raises(RuntimeError, match="not started"):
        _ = session.page


def test_close_cleans_up_a_partial_start() -> None:
    session = BrowserSession(expected_domain="127.0.0.1")

    class FakePlaywright:
        def __init__(self) -> None:
            self.stopped = False

        def stop(self) -> None:
            self.stopped = True

    fake = FakePlaywright()
    session._playwright = fake  # simulate launch() never having run
    session.close()
    assert fake.stopped
    assert session._playwright is None and session._page is None


def test_start_failure_stops_playwright_and_reraises(monkeypatch) -> None:
    import playwright.sync_api as p

    stopped = {"value": False}

    class FakeBrowserType:
        @staticmethod
        def launch(**kwargs):
            raise RuntimeError("no browser binary")

    class FakePlaywright:
        chromium = FakeBrowserType()

        def stop(self) -> None:
            stopped["value"] = True

    class FakeStarter:
        def start(self) -> FakePlaywright:
            return FakePlaywright()

    monkeypatch.setattr(p, "sync_playwright", lambda: FakeStarter())
    session = BrowserSession(expected_domain="127.0.0.1")
    with pytest.raises(RuntimeError, match="no browser binary"):
        session.start()
    assert stopped["value"]
    assert session._playwright is None and session._browser is None


# ── page settle (found on a real Greenhouse form at Checkpoint F) ──

# The script resets every input once a slow request lands: a stand-in for a client app that finishes
# starting up after the load event and re-renders the form, wiping anything typed before then.
HYDRATING_PAGE = """<!doctype html><html><body><form>
  <label for="first_name">First Name</label><input id="first_name">
</form><script>
  fetch('/slow.json').then(() => document.querySelectorAll('input').forEach(i => { i.value = ''; }));
</script></body></html>"""
# Polls forever: the network never goes quiet, so the settle wait must give up at its cap.
POLLING_PAGE = """<!doctype html><html><body><input id="x"><script>
  setInterval(() => fetch('/slow.json?' + Math.random()), 100);
</script></body></html>"""


@pytest.fixture
def slow_site(tmp_path: Path):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path), **kwargs)

        def do_GET(self):  # noqa: N802 — http.server's naming
            if self.path.startswith("/slow.json"):
                time.sleep(0.4)
                body = b"{}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            super().do_GET()

        def log_message(self, *_args):
            pass

    (tmp_path / "hydrating.html").write_text(HYDRATING_PAGE, encoding="utf-8")
    (tmp_path / "polling.html").write_text(POLLING_PAGE, encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_goto_itself_does_not_wait_for_the_page_to_settle(sessions, slow_site) -> None:
    """Navigation stays plain: only the caller that fills at once (replay) pays for a settle."""
    session = sessions(expected_domain="127.0.0.1")
    session.goto(f"{slow_site}/hydrating.html")
    session.page.fill("#first_name", "Jordan")
    session.page.wait_for_timeout(800)
    assert session.page.input_value("#first_name") == ""


def test_settle_waits_for_a_late_startup_so_a_fill_after_it_survives(sessions, slow_site) -> None:
    session = sessions(expected_domain="127.0.0.1")
    session.goto(f"{slow_site}/hydrating.html")
    session.settle()
    session.page.fill("#first_name", "Jordan")
    session.page.wait_for_timeout(800)  # the slow request landed 0.4 s after load, before the settle ended
    assert session.page.input_value("#first_name") == "Jordan"


def test_settle_is_capped_on_a_page_that_never_goes_quiet(sessions, slow_site, monkeypatch) -> None:
    from jobagent.browser import session as session_module

    monkeypatch.setattr(session_module, "SETTLE_TIMEOUT_MS", 1_000)
    session = sessions(expected_domain="127.0.0.1")
    session.goto(f"{slow_site}/polling.html")
    started = time.perf_counter()
    session.settle()  # must return, not raise
    assert time.perf_counter() - started < 3

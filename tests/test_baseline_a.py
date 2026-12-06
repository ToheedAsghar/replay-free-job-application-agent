"""Baseline A tests — e2e against the local mock ATS (and a local fill-only page).

The OpenAI SDK is mocked at the boundary (scripted responses); the browser is real
headless chromium against localhost only. No external network.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import uvicorn

from jobagent import config
from jobagent.baseline.agent_a import (
    BaselineA,
    _alias_map,
    _button_selector,
    _llm_visible_snapshot,
    _resolve_radio_value,
    _selector_for,
    _sensitive_key,
)
from jobagent.browser.session import BrowserSession
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from jobagent.validation.retry import RunLimits
from mock_ats.app import app as mock_app

TEST_PRICING = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}

WORK_AUTH_QUESTION = "Are you authorized to work in the United States?"


def _llm_response(content: str) -> MagicMock:
    return MagicMock(
        usage=MagicMock(prompt_tokens=100, completion_tokens=50),
        choices=[MagicMock(message=MagicMock(content=content))],
    )


def _script_client(tmp_path: Path, run_id: str, contents: list[str]) -> tuple[LLMClient, MagicMock]:
    sdk = MagicMock()
    sdk.chat.completions.create.side_effect = [_llm_response(c) for c in contents]
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    return LLMClient(meter=meter, run_id=run_id, sdk=sdk), sdk


def _happy_script() -> list[str]:
    resume = str(config.resolve_path("test_data/resume.pdf"))
    return [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "fill_text", "field": "Phone", "value": "(555) 123-4567"}),
        json.dumps({"action": "fill_text", "field": "City", "value": "Springfield"}),
        json.dumps({"action": "upload_file", "field": "Resume", "value": resume}),
        json.dumps({"action": "check", "field": WORK_AUTH_QUESTION, "value": "Yes"}),
        json.dumps({"action": "fill_text", "field": "Why do you want to work here?", "value": "Because."}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]


@pytest.fixture(autouse=True)
def clear_mock_submissions():
    mock_app.state.submissions.clear()
    yield
    mock_app.state.submissions.clear()


@pytest.fixture
def mock_url():
    config_ = uvicorn.Config(mock_app, host="127.0.0.1", port=0, log_level="error")
    server = uvicorn.Server(config_)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("uvicorn mock server did not start")
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/"
    server.should_exit = True
    thread.join(timeout=5)


FILL_ONLY_PAGE = """<!doctype html>
<html><body>
<form>
  <label for="full_name">Full name</label>
  <input id="full_name" name="full_name" type="text" required>
  <label for="email">Email</label>
  <input id="email" name="email" type="email" required>
  <button type="submit">Submit application</button>
</form>
</body></html>
"""


@pytest.fixture
def fill_only_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(FILL_ONLY_PAGE, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def _agent(
    client: LLMClient,
    session: BrowserSession,
    run_id: str,
    *,
    limits: RunLimits | None = None,
    allowed_uploads: list[Path] | None = None,
) -> BaselineA:
    return BaselineA(
        client=client,
        session=session,
        profile=config.load_profile(config.TEST_PROFILE_PATH),
        run_id=run_id,
        limits=limits,
        allowed_uploads=allowed_uploads,
    )


def test_baseline_a_fills_mock_form_receives_post_and_meters_every_call(tmp_path: Path, mock_url: str) -> None:
    run_id = "mock-happy"
    client, sdk = _script_client(tmp_path, run_id, _happy_script())
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, run_id)
        gate = agent.run(mock_url)

    # the shared success gate passes end-to-end
    assert gate.ok, gate.failed_checks
    # the mock recorded the application (POST received)
    assert len(mock_app.state.submissions) == 1
    assert mock_app.state.submissions[0]["city"] == "Springfield"
    assert mock_app.state.submissions[0]["work_authorization"] == "Yes"
    # JSONL row count == number of LLM calls == scripted steps
    calls = sdk.chat.completions.create.call_count
    rows = (tmp_path / "tokens.jsonl").read_text().splitlines()
    assert calls == len(_happy_script()) == 8
    assert len(rows) == calls


def test_baseline_a_run_output_prints_measured_tokens_and_cost(tmp_path: Path, mock_url: str, capsys) -> None:
    run_id = "mock-print"
    client, _ = _script_client(tmp_path, run_id, _happy_script())
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        gate = _agent(client, session, run_id).run(mock_url)
    assert gate.ok
    out = capsys.readouterr().out
    assert "8 LLM calls" in out
    assert "tokens" in out
    assert "cost $" in out


def test_baseline_a_gate_fails_when_llm_puts_wrong_value_in_a_field(tmp_path: Path, mock_url: str) -> None:
    run_id = "mock-wrong-city"
    script = _happy_script()
    script[3] = json.dumps({"action": "fill_text", "field": "City", "value": "Wrongtown"})
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        gate = _agent(client, session, run_id).run(mock_url)
    # everything else succeeded — only the profile-correctness check fails
    assert not gate.ok
    assert gate.failed_checks == ("required_fields_correct", "field:City")  # the wrong field is named


def test_baseline_a_v4_retries_once_on_invalid_llm_json_then_succeeds(tmp_path: Path, mock_url: str) -> None:
    run_id = "mock-v4-retry"
    script = ["this is not json at all", *_happy_script()]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        gate = _agent(client, session, run_id).run(mock_url)
    assert gate.ok, gate.failed_checks
    # one V4 retry call on top of the 8 scripted steps
    assert sdk.chat.completions.create.call_count == 9
    assert len((tmp_path / "tokens.jsonl").read_text().splitlines()) == 9


def test_baseline_a_real_mode_submit_is_blocked_and_gate_passes_fill_only(tmp_path: Path, fill_only_url: str) -> None:
    run_id = "real-fill-only"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(fill_only_url)
    # fill-only success: fields correct, Submit found, Submit NOT clicked (hard block fired)
    assert gate.ok, gate.failed_checks
    assert gate.failed_checks == ()
    assert sdk.chat.completions.create.call_count == 3


# ── review fixes: final-check correctness, click routing, run-loop state ──


def _bare_agent() -> BaselineA:
    return BaselineA(client=MagicMock(), session=MagicMock(), profile=config.load_profile(config.TEST_PROFILE_PATH))


def test_selector_for_uses_escaped_attribute_form() -> None:
    # raw #{id} breaks on quotes/special chars — attribute selectors do not
    assert _selector_for({"id": 'weird"id', "name": ""}) == '[id="weird\\"id"]'
    assert _selector_for({"id": "", "name": "a b"}) == '[name="a b"]'
    assert _selector_for({"id": "plain", "name": "n"}) == '[id="plain"]'


def test_resolve_radio_value_matches_value_or_label() -> None:
    entry = {"values": ["1", "0"], "labels": ["Yes", "No"]}
    assert _resolve_radio_value(entry, "1") == "1"  # raw value
    assert _resolve_radio_value(entry, "Yes") == "1"  # label → value (real forms use value="1")
    with pytest.raises(ValueError, match="not in options"):
        _resolve_radio_value(entry, "Maybe")


def test_expected_checkbox_and_non_resume_file_inputs() -> None:
    agent = _bare_agent()
    assert agent._expected("I agree", {"kind": "checkbox"}) == "checked"
    # only the resume file expects the resume; other file inputs are presence-only
    assert agent._expected("Resume", {"kind": "file"}) == "resume.pdf"
    assert agent._expected("Cover letter", {"kind": "file"}) is None
    # non-fact radio groups have no profile answer (presence-only, not "None")
    assert agent._expected("Custom question", {"kind": "radio", "name": "relocation"}) is None
    assert agent._expected("work_authorization", {"kind": "radio", "name": "work_authorization"}) == "Yes"


NON_FACT_PAGE = """<!doctype html>
<html><body>
<form>
  <label for="full_name">Full name</label><input id="full_name" name="full_name" required>
  <label for="email">Email</label><input id="email" name="email" required>
  <fieldset>
    <legend>Are you willing to relocate?</legend>
    <label><input type="radio" name="relocation" value="1" required> Yes</label>
    <label><input type="radio" name="relocation" value="0"> No</label>
  </fieldset>
  <label><input id="terms" name="terms" type="checkbox" required> I agree to the terms</label>
  <button type="submit">Submit application</button>
</form>
</body></html>
"""

NON_SUBMIT_PAGE = """<!doctype html>
<html><body>
<form>
  <label for="full_name">Full name</label><input id="full_name" name="full_name" required>
  <button type="button" id="save">Save draft</button>
  <button type="submit">Submit application</button>
</form>
</body></html>
"""


@pytest.fixture
def non_fact_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(NON_FACT_PAGE, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


@pytest.fixture
def non_submit_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(NON_SUBMIT_PAGE, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def test_baseline_a_non_fact_radio_and_required_checkbox_pass_final_check(tmp_path: Path, non_fact_url: str) -> None:
    run_id = "real-non-fact"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        # raw option value (real Greenhouse-style value="1"), label is "Yes"
        json.dumps({"action": "check", "field": "Are you willing to relocate?", "value": "1"}),
        json.dumps({"action": "check", "field": "I agree to the terms"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(non_fact_url)
    assert gate.ok, gate.failed_checks


def test_baseline_a_radio_label_is_translated_to_option_value(tmp_path: Path, non_fact_url: str) -> None:
    run_id = "real-radio-label"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "check", "field": "Are you willing to relocate?", "value": "Yes"}),  # label
        json.dumps({"action": "check", "field": "I agree to the terms"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(non_fact_url)
    assert gate.ok, gate.failed_checks


def test_baseline_a_unchecked_required_checkbox_fails_the_gate(tmp_path: Path, non_fact_url: str) -> None:
    run_id = "real-unchecked"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "check", "field": "Are you willing to relocate?", "value": "1"}),
        json.dumps({"action": "check", "field": "I agree to the terms"}),
        json.dumps({"action": "uncheck", "field": "I agree to the terms"}),  # required box ends unchecked
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(non_fact_url)
    assert not gate.ok
    assert "required_fields_correct" in gate.failed_checks


def test_baseline_a_non_submit_button_click_does_not_end_the_run(tmp_path: Path, non_submit_url: str) -> None:
    run_id = "real-save-draft"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Save draft"}),  # must NOT count as Submit
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(non_submit_url)
    assert gate.ok, gate.failed_checks
    assert sdk.chat.completions.create.call_count == 3


def test_baseline_a_wrong_value_on_last_step_still_fails_the_gate(tmp_path: Path, mock_url: str) -> None:
    run_id = "mock-stale-verify"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "fill_text", "field": "Phone", "value": "(555) 123-4567"}),
        json.dumps({"action": "fill_text", "field": "City", "value": "Springfield"}),
        json.dumps(
            {"action": "upload_file", "field": "Resume", "value": str(config.resolve_path("test_data/resume.pdf"))}
        ),
        json.dumps({"action": "check", "field": WORK_AUTH_QUESTION, "value": "Yes"}),
        json.dumps({"action": "fill_text", "field": "Why do you want to work here?", "value": "Because."}),
        # 8th and final step (max_steps=8): clobbers a verified field instead of clicking
        json.dumps({"action": "fill_text", "field": "City", "value": "Wrongtown"}),
    ]
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, run_id)
        agent.max_steps = 8
        gate = agent.run(mock_url)
    assert "required_fields_correct" in gate.failed_checks


def test_baseline_a_permanent_v4_failure_stops_prompting_that_field(tmp_path: Path, fill_only_url: str) -> None:
    run_id = "real-v4-exhausted"
    bad = json.dumps({"action": "explode", "field": "Full name", "value": "x"})
    script = [
        bad,  # V4 attempt 1
        bad,  # V4 attempt 2 → field-fail, permanently failed for this run
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "click", "field": "Submit application"}),  # must never be reached
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(fill_only_url)
    # 2 failed attempts + 1 fill for the other field, then stop — no fix-hint loop, no submit
    assert sdk.chat.completions.create.call_count == 3
    assert not gate.ok
    assert "required_fields_correct" in gate.failed_checks


def test_baseline_a_recovers_from_autofill_overwrite_before_submit(tmp_path: Path, mock_url: str) -> None:
    """Resume-upload auto-fill overwrite: clobbered field is caught and re-filled before Submit."""
    run_id = "mock-overwrite"
    resume = str(config.resolve_path("test_data/resume.pdf"))
    script = [
        json.dumps({"action": "fill_text", "field": "City", "value": "Springfield"}),
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "fill_text", "field": "Phone", "value": "(555) 123-4567"}),
        json.dumps({"action": "upload_file", "field": "Resume", "value": resume}),
        json.dumps({"action": "check", "field": WORK_AUTH_QUESTION, "value": "Yes"}),
        json.dumps({"action": "fill_text", "field": "Why do you want to work here?", "value": "Because."}),
        json.dumps({"action": "fill_text", "field": "City", "value": "Springfield"}),  # recovery fill
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    state = {"session": None, "i": 0}

    def side_effect(**kwargs):
        idx = state["i"]
        state["i"] += 1
        if idx == 1:
            # simulate the page's auto-fill clobbering City right after it was filled
            state["session"].page.evaluate('() => { document.querySelector("#city").value = "AUTO-FILLED"; }')
        return _llm_response(script[idx])

    sdk = MagicMock()
    sdk.chat.completions.create.side_effect = side_effect
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    client = LLMClient(meter=meter, run_id=run_id, sdk=sdk)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        state["session"] = session
        gate = _agent(client, session, run_id).run(mock_url)
    assert gate.ok, gate.failed_checks
    assert mock_app.state.submissions[0]["city"] == "Springfield"
    assert sdk.chat.completions.create.call_count == 9
    assert len((tmp_path / "tokens.jsonl").read_text().splitlines()) == 9


# ── review criticals: V8 RunGuard wiring + sensitive-field isolation ──


def _limits(session: BrowserSession, **overrides) -> RunLimits:
    defaults = {
        "max_tokens_per_run": 1_000_000,
        "max_usd_per_run": 10.0,
        "max_actions_per_page": 100,
        "expected_domain": session.expected_domain,
    }
    defaults.update(overrides)
    return RunLimits(**defaults)


def test_baseline_a_token_cap_stops_run_and_reports_which_check(tmp_path: Path, mock_url: str, capsys) -> None:
    run_id = "v8-token-cap"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)  # 150 tokens/call → cap of 100 trips on call 2
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, run_id, limits=_limits(session, max_tokens_per_run=100))
        gate = agent.run(mock_url)
    assert not gate.ok
    assert any("token cap" in c for c in gate.failed_checks)
    assert sdk.chat.completions.create.call_count == 1  # stopped before call 2
    assert "token cap" in capsys.readouterr().out  # the stop report names the check


def test_baseline_a_dollar_cap_stops_run_and_reports_which_check(tmp_path: Path, mock_url: str, capsys) -> None:
    run_id = "v8-dollar-cap"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)  # first call costs $0.000045 → cap 1e-9 trips on call 2
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, run_id, limits=_limits(session, max_usd_per_run=1e-9))
        gate = agent.run(mock_url)
    assert not gate.ok
    assert any("dollar cap" in c for c in gate.failed_checks)
    assert sdk.chat.completions.create.call_count == 1
    assert "dollar cap" in capsys.readouterr().out


def test_baseline_a_max_actions_per_page_stops_run_and_reports(tmp_path: Path, mock_url: str, capsys) -> None:
    run_id = "v8-max-actions"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "fill_text", "field": "Phone", "value": "(555) 123-4567"}),
        json.dumps({"action": "fill_text", "field": "City", "value": "Springfield"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, run_id, limits=_limits(session, max_actions_per_page=2))
        gate = agent.run(mock_url)
    assert not gate.ok
    assert any("max actions per page" in c for c in gate.failed_checks)
    assert sdk.chat.completions.create.call_count == 3  # 2 actions executed, 3rd call's action trips the guard
    assert "max actions per page" in capsys.readouterr().out


TWO_PAGE = {
    # page 1 keeps a required field unfilled when Next is clicked, so V3 stays in
    # CONTINUE (not UNKNOWN — no submit button here yet) and the LLM may navigate
    "1.html": """<!doctype html><html><body><form>
      <label for="full_name">Full name</label><input id="full_name" name="full_name" required>
      <label for="email">Email</label><input id="email" name="email" required>
      <button type="button" onclick="location.href='2.html'">Next</button>
    </form></body></html>""",
    "2.html": """<!doctype html><html><body><form>
      <label for="email">Email</label><input id="email" name="email" required>
      <button type="submit">Submit application</button>
    </form></body></html>""",
}


@pytest.fixture
def two_page_url(tmp_path: Path):
    for name, html in TWO_PAGE.items():
        (tmp_path / name).write_text(html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/1.html"
    server.shutdown()


def test_baseline_a_page_advance_resets_the_action_counter(tmp_path: Path, two_page_url: str) -> None:
    run_id = "v8-page-advance"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Next"}),  # page 1: actions 1+2
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "click", "field": "Submit application"}),  # page 2: counter must have reset
    ]
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        # cap of 2 only survives if PAGE_ADVANCED resets the counter
        agent = _agent(client, session, run_id, limits=_limits(session, max_actions_per_page=2))
        gate = agent.run(two_page_url)
    assert gate.ok, gate.failed_checks


SENSITIVE_PAGE = """<!doctype html>
<html><body>
<form>
  <label for="full_name">Full name</label><input id="full_name" name="full_name" required>
  <label for="heard">How did you hear about us?</label>
  <input id="heard" name="heard" type="text" required>
  <button type="submit">Submit application</button>
</form>
</body></html>
"""


@pytest.fixture
def sensitive_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(SENSITIVE_PAGE, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def test_baseline_a_sensitive_field_filled_from_profile_without_llm(tmp_path: Path, sensitive_url: str) -> None:
    run_id = "sensitive-code-fill"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(sensitive_url)
    assert gate.ok, gate.failed_checks  # includes profile-correctness of the sensitive field
    # zero LLM calls for the sensitive field: only name + click
    assert sdk.chat.completions.create.call_count == 2
    # the sensitive section never appears in any prompt
    for call in sdk.chat.completions.create.call_args_list:
        messages = call.kwargs["messages"]
        assert not any('"sensitive"' in m["content"] for m in messages)


def test_baseline_a_ai_answer_for_sensitive_field_is_never_accepted(tmp_path: Path, sensitive_url: str) -> None:
    run_id = "sensitive-reject"
    script = [
        json.dumps({"action": "fill_text", "field": "How did you hear about us?", "value": "Some AI guess"}),
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(sensitive_url)
    # the AI-targeted attempt is rejected by V1 (field not offered to the LLM);
    # the code-filled profile value stands and the gate still passes
    assert gate.ok, gate.failed_checks
    assert sdk.chat.completions.create.call_count == 3  # V4-rejected attempt + retried fill + click


# ── review round 2: guard propagation, sensitive detection, button selectors ──


def test_run_limit_trips_during_sensitive_fill(tmp_path: Path, sensitive_url: str, capsys) -> None:
    """V8 stop must not be swallowed by _fill_sensitive's per-field error handling."""
    run_id = "v8-sensitive-trip"
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        # cap 0: the sensitive fill's own note_action must stop the run before any LLM call
        agent = _agent(client, session, run_id, limits=_limits(session, max_actions_per_page=0))
        gate = agent.run(sensitive_url)
    assert not gate.ok
    assert any("max actions per page" in c for c in gate.failed_checks)
    assert sdk.chat.completions.create.call_count == 0  # stopped before the first AI call
    assert "max actions per page" in capsys.readouterr().out


def test_llm_visible_snapshot_strips_legend_grouped_fields() -> None:
    snapshot = {
        "fields": [
            {
                "tag": "input",
                "type": "radio",
                "id": "",
                "name": "q_123",
                "label": "Male",  # option label alone is not sensitive — the legend is
                "legend": "What is your gender?",
                "required": True,
            }
        ],
        "buttons": [],
    }
    assert _llm_visible_snapshot(snapshot)["fields"] == []


def test_sensitive_key_uses_word_boundaries() -> None:
    assert _sensitive_key("What is your race?") == "race"
    assert _sensitive_key("Trace ID") is None  # 'race' must not match inside 'trace'
    assert _sensitive_key("Security clearance") is None
    assert _sensitive_key("Pronouns") == "pronouns"
    assert _sensitive_key("Do you have a criminal record?") == "criminal_record"


def test_button_selector_covers_value_aria_label_and_alt() -> None:
    sel = _button_selector({"id": "", "text": "Apply"})
    assert 'button:text-is("Apply")' in sel
    assert 'button[aria-label="Apply"]' in sel  # icon button: empty innerText, aria-label only
    assert '[value="Apply"]' in sel  # input[type=submit|button] without id
    assert '[aria-label="Apply"]' in sel  # input with only an aria-label
    assert '[alt="Apply"]' in sel  # input[type=image] with only an alt


def test_baseline_a_accepts_name_or_id_as_field_alias(tmp_path: Path, mock_url: str) -> None:
    """Live LLMs often send the input's name/id instead of the snapshot label — accept both."""
    run_id = "mock-name-alias"
    resume = str(config.resolve_path("test_data/resume.pdf"))
    script = [
        json.dumps({"action": "fill_text", "field": "full_name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "fill_text", "field": "phone", "value": "(555) 123-4567"}),
        json.dumps({"action": "fill_text", "field": "city", "value": "Springfield"}),
        json.dumps({"action": "upload_file", "field": "resume", "value": resume}),
        json.dumps({"action": "check", "field": "work_authorization", "value": "Yes"}),
        json.dumps({"action": "fill_text", "field": "why_this_role", "value": "Because."}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, _ = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        gate = _agent(client, session, run_id).run(mock_url)
    assert gate.ok, gate.failed_checks
    assert mock_app.state.submissions[0]["city"] == "Springfield"


# ── exit-check findings: aria-required, custom dropdowns, unmounted file input ──


def test_baseline_a_fails_gate_when_aria_required_field_is_empty(tmp_path: Path) -> None:
    """Greenhouse marks required via aria-required, not the HTML required attribute."""
    page = """<!doctype html><html><body><form>
      <label for="email">Email</label>
      <input id="email" name="email" type="text" aria-required="true">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        # no fill in the script — only a click. If aria-required is detected, the empty
        # required field must fail the gate (the vacuous pass is the bug being tested).
        script = [json.dumps({"action": "click", "field": "Submit application"})]
        client, _ = _script_client(tmp_path, "aria-required", script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, "aria-required").run(url)
        assert "required_fields_correct" in gate.failed_checks
    finally:
        server.shutdown()


def _serve(tmp_path: Path, page: str) -> tuple[ThreadingHTTPServer, str]:
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/index.html"


def test_baseline_a_required_custom_dropdown_left_empty_fails_the_gate_by_name(tmp_path: Path) -> None:
    """Phase 5: a required react-select combobox nobody filled is a named gate failure, never a skip."""
    server, url = _serve(
        tmp_path,
        """<!doctype html><html><body><form>
      <label for="email">Email</label>
      <input id="email" name="email" type="text" aria-required="true">
      <label for="auth">Are you authorized to work in the U.S.?</label>
      <input id="auth" role="combobox" aria-haspopup="list" aria-required="true" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>""",
    )
    try:
        run_id = "combobox-required"
        script = [
            json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        client, sdk = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, run_id).run(url)
        assert not gate.ok
        assert gate.failed_checks[0] == "required_fields_correct"
        assert "field:Are you authorized to work in the U.S.?" in gate.failed_checks
        # the combobox is never offered to the model: no V1-rejected attempts at it
        assert sdk.chat.completions.create.call_count == 1
        sent = json.dumps(sdk.chat.completions.create.call_args_list[0].kwargs["messages"])
        assert "authorized to work in the U.S." not in sent
    finally:
        server.shutdown()


def test_baseline_a_optional_and_hidden_comboboxes_do_not_fail_the_gate(tmp_path: Path) -> None:
    """An optional dropdown, and a hidden widget combobox (the phone country search), change nothing."""
    server, url = _serve(
        tmp_path,
        """<!doctype html><html><body><form>
      <label for="email">Email</label>
      <input id="email" name="email" type="text" aria-required="true">
      <label for="color">Favourite colour</label>
      <input id="color" role="combobox" aria-haspopup="list" type="text">
      <div style="display:none"><input id="iti-search" type="search" role="combobox" aria-required="true"></div>
      <button type="submit">Submit application</button>
    </form></body></html>""",
    )
    try:
        run_id = "combobox-optional"
        script = [
            json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        client, sdk = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, run_id).run(url)
        assert gate.ok, gate.failed_checks
        assert sdk.chat.completions.create.call_count == 2
    finally:
        server.shutdown()


def test_baseline_a_readback_works_when_file_input_unmounts_after_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Greenhouse removes the <input type=file> after selection; the chip shows the name."""
    page = """<!doctype html><html><body><form>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" aria-required="true">
      <label for="resume">Resume</label>
      <input id="resume" name="resume" type="file" aria-required="true"
             onchange="const n=this.files[0].name; this.insertAdjacentHTML('afterend','<p id=&quot;chip&quot;>'+n+'</p>'); this.remove();">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"

    # spy on V2 read-backs to prove the upload check actually saw the filename
    import jobagent.baseline.agent_a as agent_mod

    seen: list[dict] = []
    real_verify = agent_mod.verify_readback

    def spy(**kwargs):
        seen.append(kwargs)
        return real_verify(**kwargs)

    monkeypatch.setattr(agent_mod, "verify_readback", spy)
    try:
        run_id = "unmount-upload"
        resume = str(config.resolve_path("test_data/resume.pdf"))
        script = [
            json.dumps({"action": "upload_file", "field": "Resume", "value": resume}),
            json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        client, _ = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, run_id).run(url)
        assert gate.ok, gate.failed_checks
        uploads = [k for k in seen if k.get("action_type") == "upload_file"]
        assert uploads, "upload read-back never ran"
        # without the chip fallback this is '' (input unmounted) and V2 fails
        assert uploads[0]["actual"].rstrip().endswith("resume.pdf"), uploads[0]
    finally:
        server.shutdown()


def test_sensitive_markers_cover_transgender_and_orientation_wording() -> None:
    assert _sensitive_key("Are you a person of transgender experience?") == "lgbtq"
    assert _sensitive_key("What sexual orientation do you most closely identify with?") == "lgbtq"


def test_baseline_a_radio_option_label_aliases_to_group(tmp_path: Path, mock_url: str) -> None:
    """Live LLMs often send the option label ('Yes') as the field — alias it to the group."""
    run_id = "radio-option-alias"
    resume = str(config.resolve_path("test_data/resume.pdf"))
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "fill_text", "field": "Phone", "value": "(555) 123-4567"}),
        json.dumps({"action": "fill_text", "field": "City", "value": "Springfield"}),
        json.dumps({"action": "upload_file", "field": "Resume", "value": resume}),
        json.dumps({"action": "check", "field": "Yes", "value": "Yes"}),  # option label, not the group key
        json.dumps({"action": "fill_text", "field": "Why do you want to work here?", "value": "Because."}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        gate = _agent(client, session, run_id).run(mock_url)
    assert gate.ok, gate.failed_checks
    # no V4 detours: the option label resolves on the first attempt
    assert sdk.chat.completions.create.call_count == 8
    assert mock_app.state.submissions[0]["work_authorization"] == "Yes"


# ── review round: chip scoping, alias ambiguity, combobox-only pages ──


def test_two_unmounting_file_inputs_read_their_own_chips(tmp_path: Path) -> None:
    """Each file field's read-back must see ITS chip — not the first filename on the page."""
    page = """<!doctype html><html><body><form>
      <label for="resume">Resume</label>
      <input id="resume" name="resume" type="file" aria-required="true"
             onchange="const n=this.files[0].name; this.insertAdjacentHTML('afterend','<p>'+n+' (Remove)</p>'); this.remove();">
      <label for="cover_letter">Cover Letter</label>
      <input id="cover_letter" name="cover_letter" type="file"
             onchange="const n=this.files[0].name; this.insertAdjacentHTML('afterend','<p>'+n+' (Remove)</p>'); this.remove();">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        run_id = "two-file-chips"
        # both files are explicitly allowed for this agent
        resume = str(tmp_path / "resume.pdf")
        Path(resume).write_bytes(b"%PDF-1.4 resume")
        cover = str(tmp_path / "cover.pdf")
        Path(cover).write_bytes(b"%PDF-1.4 cover")
        script = [
            json.dumps({"action": "upload_file", "field": "Resume", "value": resume}),
            json.dumps({"action": "upload_file", "field": "Cover Letter", "value": cover}),
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        client, sdk = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            agent = _agent(client, session, run_id, allowed_uploads=[Path(resume), Path(cover)])
            gate = agent.run(url)
        assert gate.ok, gate.failed_checks
        # no V4 detours: each read-back matched its own chip ("name (Remove)" format included)
        assert sdk.chat.completions.create.call_count == 3
    finally:
        server.shutdown()


def test_alias_map_rejects_ambiguous_and_covers_all_radio_ids() -> None:
    index = {
        "Email": {"kind": "text", "name": "email", "id": "e1"},
        "Backup email": {"kind": "text", "name": "email", "id": "e2"},  # shared name → ambiguous
        "Relocate?": {
            "kind": "radio",
            "name": "relocate",
            "ids": ["r1", "r2"],
            "values": ["Yes", "No"],
            "labels": ["Yes", "No"],
        },
    }
    aliases = _alias_map(index)
    assert aliases["e1"] == "Email"
    assert aliases["e2"] == "Backup email"
    assert "email" not in aliases  # shared name must NOT silently first-win
    assert aliases["relocate"] == "Relocate?"
    assert aliases["r1"] == "Relocate?"  # every option id addresses the group
    assert aliases["r2"] == "Relocate?"
    assert aliases["yes"] == "Relocate?"


def test_radio_alias_unaffected_by_sensitive_group_ambiguity(tmp_path: Path) -> None:
    """A sensitive Yes/No group must not block aliasing the non-sensitive Yes/No group."""
    page = """<!doctype html><html><body><form>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" aria-required="true">
      <fieldset>
        <legend>Do you have a disability?</legend>
        <label><input type="radio" name="disability_q" value="Yes" required> Yes</label>
        <label><input type="radio" name="disability_q" value="No"> No</label>
      </fieldset>
      <fieldset>
        <legend>Are you authorized to work in the U.S.?</legend>
        <label><input type="radio" name="auth_q" value="Yes" required> Yes</label>
        <label><input type="radio" name="auth_q" value="No"> No</label>
      </fieldset>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        run_id = "sensitive-alias"
        script = [
            json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
            json.dumps({"action": "check", "field": "Yes", "value": "Yes"}),  # must hit auth, not disability
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        client, sdk = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, run_id).run(url)
        assert gate.ok, gate.failed_checks  # includes auth="Yes" and code-filled disability="No"
        assert sdk.chat.completions.create.call_count == 3
    finally:
        server.shutdown()


def test_combobox_only_page_fails_gate_instead_of_vacuous_pass(tmp_path: Path) -> None:
    """A page with no drivable fields must report UNKNOWN and fail — never pass with 0 filled."""
    page = """<!doctype html><html><body><form>
      <label for="q1">Pick one</label>
      <input id="q1" role="combobox" aria-haspopup="list" aria-required="true" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        run_id = "combobox-only"
        script = [json.dumps({"action": "click", "field": "Submit application"})]
        client, sdk = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, run_id).run(url)
        assert not gate.ok
        assert "required_fields_correct" in gate.failed_checks
        assert sdk.chat.completions.create.call_count == 0  # UNKNOWN stops before any AI call
    finally:
        server.shutdown()


def test_native_select_with_combobox_role_is_drivable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """role=combobox on a real <select> is the ARIA pattern — must NOT be skipped."""
    page = """<!doctype html><html><body><form>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" aria-required="true">
      <label for="auth">Authorized?</label>
      <select id="auth" name="auth" role="combobox" aria-required="true">
        <option>Yes</option><option>No</option>
      </select>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        run_id = "select-combobox"
        script = [
            json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
            json.dumps({"action": "select_option", "field": "Authorized?", "value": "Yes"}),
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        import jobagent.baseline.agent_a as agent_mod

        seen: list[dict] = []
        real_verify = agent_mod.verify_readback

        def spy(**kwargs):
            seen.append(kwargs)
            return real_verify(**kwargs)

        monkeypatch.setattr(agent_mod, "verify_readback", spy)
        client, sdk = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            gate = _agent(client, session, run_id).run(url)
        assert gate.ok, gate.failed_checks
        assert sdk.chat.completions.create.call_count == 3
        selects = [k for k in seen if k.get("action_type") == "select_option"]
        assert selects, "the native select was never executed (skipped as a custom dropdown?)"
        assert selects[0]["actual"] == "Yes"
    finally:
        server.shutdown()


def test_combobox_skip_is_logged_once_per_run(tmp_path: Path, caplog) -> None:
    page = """<!doctype html><html><body><form>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" aria-required="true">
      <input id="q1" role="combobox" aria-haspopup="list" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        run_id = "log-once"
        script = [
            json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
            json.dumps({"action": "click", "field": "Submit application"}),
        ]
        client, _ = _script_client(tmp_path, run_id, script)
        with caplog.at_level(logging.WARNING, logger="jobagent.baseline.agent_a"):
            with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
                gate = _agent(client, session, run_id).run(url)
        assert gate.ok, gate.failed_checks
        skip_logs = [r for r in caplog.records if "custom dropdown(s)" in r.message]
        assert len(skip_logs) == 1, f"expected exactly one skip log, got {len(skip_logs)}"
    finally:
        server.shutdown()


# ── review nits: alias strip symmetry and post-loop drivable nuance ──


def test_alias_lookup_strips_whitespace_like_the_map(tmp_path: Path, fill_only_url: str) -> None:
    """A whitespace-padded field must resolve exactly like the map's normalized keys."""
    run_id = "alias-strip"
    script = [
        json.dumps({"action": "fill_text", "field": " Full name ", "value": "Jordan Example"}),
        json.dumps({"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, run_id, script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, run_id).run(fill_only_url)
    assert gate.ok, gate.failed_checks
    assert sdk.chat.completions.create.call_count == 3


FILE_ONLY_PAGE = """<!doctype html><html><body><form>
  <label for="resume">Resume</label>
  <input id="resume" name="resume" type="file" aria-required="true"
         onchange="const n=this.files[0].name; this.insertAdjacentHTML('afterend','<p>'+n+'</p>'); this.remove();">
  <button type="submit">Submit application</button>
</form></body></html>"""


def test_post_loop_verify_survives_all_fields_unmounting(tmp_path: Path) -> None:
    """Hitting the step cap right after a successful upload must not mark the run unverified."""
    (tmp_path / "index.html").write_text(FILE_ONLY_PAGE, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        run_id = "unmount-cap"
        resume = str(tmp_path / "resume.pdf")
        Path(resume).write_bytes(b"%PDF-1.4")
        script = [json.dumps({"action": "upload_file", "field": "Resume", "value": resume})]
        client, _ = _script_client(tmp_path, run_id, script)
        with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
            agent = _agent(client, session, run_id, allowed_uploads=[Path(resume)])
            agent.max_steps = 1  # cap right after the upload executes
            gate = agent.run(url)
        # the upload was V2-verified at fill time; unmounting must not void it
        assert gate.ok, gate.failed_checks
    finally:
        server.shutdown()


# ── exit-check prep: recorder wiring (learn-once seam) ──


def test_baseline_a_records_verified_actions_to_playbook(tmp_path: Path, mock_url: str) -> None:
    """Demo 1 mechanic: a full AI run + recorder → per-field playbook (V5: verified only)."""
    from jobagent.recorder import PlaybookBuilder

    run_id = "record-run"
    builder = PlaybookBuilder("greenhouse")
    client, _ = _script_client(tmp_path, run_id, _happy_script())
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, run_id)
        agent.builder = builder
        gate = agent.run(mock_url)
    assert gate.ok, gate.failed_checks

    playbook = builder.build()
    by_field = {step.field: step for step in playbook.steps}
    assert by_field["Full name"].value == "Jordan Example"
    assert by_field["Full name"].action == "fill_text"
    assert by_field["Resume"].action == "upload_file"
    assert by_field["Are you authorized to work in the United States?"].value == "Yes"
    # every recorded step carries at least one successful strategy (V5: verified-only);
    # zero-success candidates are seeded fallbacks by design
    assert all(any(s.successes >= 1 for s in step.strategies) for step in playbook.steps)
    # clicks are never recorded (replay is fill-only)
    assert all(step.action != "click" for step in playbook.steps)


def test_main_record_then_replay_runner_roundtrip(
    tmp_path: Path, mock_url: str, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """agent_a.main(--record) → replay runner finds the SAME family and reports IDENTICAL."""
    import jobagent.baseline.agent_a as agent_mod
    from jobagent.replay.__main__ import main as replay_main

    scripted, _ = _script_client(tmp_path, "roundtrip", _happy_script())
    monkeypatch.setattr(agent_mod, "LLMClient", lambda meter=None, run_id="": scripted)
    store_root = tmp_path / "store"

    profile_args = ["--profile", str(config.TEST_PROFILE_PATH)]
    code = agent_mod.main(
        [mock_url, "--mock", "--record", "--store-root", str(store_root), "--run-id", "roundtrip", *profile_args]
    )
    assert code == 0
    assert "playbook saved" in capsys.readouterr().out

    code = replay_main(
        [
            mock_url,
            "--store-root",
            str(store_root),
            "--no-ask",
            "--role",
            "Engineer",
            "--company",
            "Acme",
            *profile_args,
        ]
    )
    out = capsys.readouterr().out
    assert code == 0, out
    assert "REPLAY DETERMINISM: IDENTICAL" in out
    assert "LLM calls during replay: 0" in out


def test_failed_run_does_not_overwrite_a_working_playbook(
    tmp_path: Path, mock_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gate-failed run must never clobber an existing playbook."""
    import jobagent.baseline.agent_a as agent_mod

    # a known-good playbook for the family, already in the store
    from jobagent.recorder import PlaybookBuilder, PlaybookStore
    from jobagent.recorder import ats_family as family_of

    seed_builder = PlaybookBuilder("tmp-family")
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        session.goto(mock_url)
        seed_builder.ats_family = family_of(mock_url, session.snapshot())
    seed_builder.record_success(
        field="City",
        action="fill_text",
        value="Springfield",
        selector='[id="city"]',
        selector_type="css",
        verified=True,
    )
    store_root = tmp_path / "store"
    store = PlaybookStore(root=store_root)
    seeded = store.save(seed_builder.build())
    before = seeded.read_bytes()

    bad_script = list(_happy_script())
    bad_script[3] = json.dumps({"action": "fill_text", "field": "City", "value": "Wrongtown"})  # gate fails
    scripted, _ = _script_client(tmp_path, "failing-run", bad_script)
    monkeypatch.setattr(agent_mod, "LLMClient", lambda meter=None, run_id="": scripted)
    code = agent_mod.main(
        [mock_url, "--mock", "--record", "--store-root", str(store_root), "--run-id", "failing-run"]
        + ["--profile", str(config.TEST_PROFILE_PATH)]
    )
    assert code == 1
    assert seeded.read_bytes() == before  # untouched


def test_baseline_a_does_not_record_free_text_the_templates_answer(tmp_path: Path, mock_url: str) -> None:
    """The learn run has no role or company, so its text for such a question must never be replayed."""
    from jobagent.recorder import PlaybookBuilder

    builder = PlaybookBuilder("greenhouse")
    client, _ = _script_client(tmp_path, "no-template-text", _happy_script())
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        agent = _agent(client, session, "no-template-text")
        agent.builder = builder
        assert agent.run(mock_url).ok
    fields = {step.field for step in builder.build().steps}
    assert "Why do you want to work here?" not in fields
    assert {"Full name", "Resume"} <= fields  # everything else is still learned


# ── Task 19: demographic-data consent is a profile setting, never an AI answer ──

CONSENT_LABEL = "I consent to the collection of my voluntary demographic data"
CONSENT_PAGE = f"""<!doctype html>
<html><body>
<form>
  <label for="full_name">Full name</label><input id="full_name" name="full_name" required>
  <label for="consent"><input id="consent" name="consent" type="checkbox" required> {CONSENT_LABEL}</label>
  <button type="submit">Submit application</button>
</form>
</body></html>
"""


@pytest.fixture
def consent_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(CONSENT_PAGE, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/index.html"
    server.shutdown()


def test_sensitive_key_matches_only_demographic_consent() -> None:
    assert _sensitive_key(CONSENT_LABEL) == "consent_demographic_data"
    assert _sensitive_key("I consent to the use of my self-identification data") == "consent_demographic_data"
    assert _sensitive_key("Demographic survey: I give my consent") == "consent_demographic_data"
    # EEO consent text often names the categories: consent wins over gender/race/disability/veteran
    for label in (
        "I consent to the collection of my voluntary gender and race data",
        "I consent to voluntary disability self-identification",
        "I consent: demographic survey (veteran status)",
    ):
        assert _sensitive_key(label) == "consent_demographic_data", label
    assert _sensitive_key("What is your gender?") == "gender"  # plain questions are unaffected
    # a candidate privacy-policy agreement is its own user-set value (Phase 5); other consent boxes are out of scope
    assert _sensitive_key("I consent to the privacy policy") == "consent_privacy_policy"
    assert _sensitive_key("I consent to data retention for 2 years") is None
    assert _sensitive_key("Voluntary self-identification survey") is None


def _consent_agent(client: LLMClient, session: BrowserSession, run_id: str, consent: str | None) -> BaselineA:
    profile = config.load_profile(config.TEST_PROFILE_PATH)
    profile["sensitive"].pop("consent_demographic_data", None)
    if consent is not None:
        profile["sensitive"]["consent_demographic_data"] = consent
    return BaselineA(client=client, session=session, profile=profile, run_id=run_id)


def test_consent_checkbox_filled_from_profile_with_no_llm_call(tmp_path: Path, consent_url: str) -> None:
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, "consent-set", script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _consent_agent(client, session, "consent-set", "Yes").run(consent_url)
        assert session.page.is_checked("#consent")
    assert gate.ok, gate.failed_checks
    assert sdk.chat.completions.create.call_count == 2  # name + click only
    for call in sdk.chat.completions.create.call_args_list:
        assert "consent" not in json.dumps(call.kwargs["messages"]).lower()


def test_consent_set_to_no_leaves_box_unchecked_with_no_llm_call(tmp_path: Path, consent_url: str) -> None:
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, "consent-no", script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        _consent_agent(client, session, "consent-no", "No").run(consent_url)
        assert not session.page.is_checked("#consent")
    assert sdk.chat.completions.create.call_count == 1  # the name only: the box is never asked, no submit click


def test_consent_missing_setting_leaves_box_empty_and_run_not_ok(tmp_path: Path, consent_url: str) -> None:
    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, "consent-missing", script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _consent_agent(client, session, "consent-missing", None).run(consent_url)
        assert not session.page.is_checked("#consent")
    assert not gate.ok
    assert sdk.chat.completions.create.call_count == 1  # the name only: the box is never asked, no submit click
    for call in sdk.chat.completions.create.call_args_list:
        assert "consent" not in json.dumps(call.kwargs["messages"]).lower()

"""Baseline A tests — e2e against the local mock ATS (and a local fill-only page).

The OpenAI SDK is mocked at the boundary (scripted responses); the browser is real
headless chromium against localhost only. No external network.
"""

from __future__ import annotations

import json
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import uvicorn

from jobagent import config
from jobagent.baseline.agent_a import BaselineA
from jobagent.browser.session import BrowserSession
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from mock_ats.app import app as mock_app

TEST_PRICING = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}

FULL_NAME = "Are you authorized to work in the United States?"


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
        json.dumps({"action": "check", "field": FULL_NAME, "value": "Yes"}),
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


def _agent(client: LLMClient, session: BrowserSession, run_id: str) -> BaselineA:
    return BaselineA(client=client, session=session, profile=config.load_profile(), run_id=run_id)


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
    assert gate.failed_checks == ("required_fields_correct",)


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

"""Baseline B tests — AI once per page: one metered call returns every action for the page.

The OpenAI SDK is mocked at the boundary; the browser is real headless chromium on localhost.
"""

from __future__ import annotations

import json
from pathlib import Path

from test_baseline_a import (  # noqa: F401 — fixtures + helpers shared with the Baseline A suite
    WORK_AUTH_QUESTION,
    _happy_script,
    _script_client,
    clear_mock_submissions,
    fill_only_url,
    mock_url,
    sensitive_url,
)

from jobagent import config
from jobagent.baseline.agent_b import BaselineB
from jobagent.browser.session import BrowserSession
from mock_ats.app import app as mock_app


def _agent(client, session, run_id: str) -> BaselineB:
    return BaselineB(
        client=client, session=session, profile=config.load_profile(config.TEST_PROFILE_PATH), run_id=run_id
    )


def _page_reply(actions: list[dict] | None = None) -> str:
    return json.dumps(actions if actions is not None else [json.loads(a) for a in _happy_script()])


def test_one_call_fills_the_mock_form_and_the_post_is_received(tmp_path: Path, mock_url: str) -> None:
    client, sdk = _script_client(tmp_path, "b-happy", [_page_reply()])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=True) as session:
        gate = _agent(client, session, "b-happy").run(mock_url)
    assert gate.ok, gate.failed_checks
    assert len(mock_app.state.submissions) == 1
    assert mock_app.state.submissions[0]["city"] == "Springfield"
    assert sdk.chat.completions.create.call_count == 1  # the whole page in ONE call
    rows = (tmp_path / "tokens.jsonl").read_text().splitlines()
    assert len(rows) == 1 and json.loads(rows[0])["purpose"] == "step-decision"  # metered through the shared client


def test_an_invalid_action_fails_only_its_field_and_is_retried_once(tmp_path: Path, mock_url: str) -> None:
    actions = [json.loads(a) for a in _happy_script()]
    bad = [dict(a) for a in actions]
    bad[3] = {"action": "fill_text", "field": "Town", "value": "Springfield"}  # "Town" is not on the page (V1)
    fixed_city = [{"action": "fill_text", "field": "City", "value": "Springfield"}]
    client, sdk = _script_client(tmp_path, "b-retry", [_page_reply(bad), _page_reply(fixed_city)])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, "b-retry").run(mock_url)
        assert session.page.input_value('[name="city"]') == "Springfield"
    assert gate.ok, gate.failed_checks
    assert sdk.chat.completions.create.call_count == 2  # one page call + at most ONE retry (V4)
    retry_prompt = json.dumps(sdk.chat.completions.create.call_args_list[1].kwargs["messages"])
    assert "Town" in retry_prompt and "does not exist" in retry_prompt  # the concrete error


def test_a_field_that_fails_twice_is_reported_and_the_run_is_not_ok(tmp_path: Path, mock_url: str) -> None:
    actions = [json.loads(a) for a in _happy_script()]
    bad = [dict(a) for a in actions]
    bad[3] = {"action": "fill_text", "field": "Town", "value": "Springfield"}
    client, sdk = _script_client(tmp_path, "b-fail", [_page_reply(bad), _page_reply(bad[3:4])])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, "b-fail").run(mock_url)
        assert session.page.input_value('[name="full_name"]') == "Jordan Example"  # the other fields stand
        assert session.page.input_value('[name="city"]') == ""
    assert not gate.ok
    assert sdk.chat.completions.create.call_count == 2  # never a third call


def test_a_reply_that_is_not_a_json_array_is_retried_once_then_fails(tmp_path: Path, mock_url: str) -> None:
    client, sdk = _script_client(tmp_path, "b-prose", ["Sure! Here is what I would do.", "still prose"])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, "b-prose").run(mock_url)
    assert not gate.ok
    assert sdk.chat.completions.create.call_count == 2


def test_real_domain_run_is_fill_only_with_the_same_gate(tmp_path: Path, fill_only_url: str) -> None:
    reply = _page_reply(
        [
            {"action": "fill_text", "field": "Full name", "value": "Jordan Example"},
            {"action": "fill_text", "field": "Email", "value": "jordan.example@example.com"},
            {"action": "click", "field": "Submit application"},
        ]
    )
    client, sdk = _script_client(tmp_path, "b-real", [reply])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, "b-real").run(fill_only_url)
    assert gate.ok, gate.failed_checks  # Submit found, hard block fired, never clicked
    assert sdk.chat.completions.create.call_count == 1


def test_sensitive_fields_are_code_filled_and_never_sent_to_the_model(tmp_path: Path, sensitive_url: str) -> None:
    reply = _page_reply([{"action": "fill_text", "field": "Full name", "value": "Jordan Example"}])
    client, sdk = _script_client(tmp_path, "b-sensitive", [reply])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        gate = _agent(client, session, "b-sensitive").run(sensitive_url)
        assert session.page.input_value("#heard") == "Company career site"  # from the profile, by code
    assert gate.ok, gate.failed_checks
    for call in sdk.chat.completions.create.call_args_list:
        sent = json.dumps(call.kwargs["messages"])
        assert '"sensitive"' not in sent and "How did you hear" not in sent and "Company career site" not in sent


def test_main_appends_a_baseline_b_manifest_row(tmp_path: Path, mock_url: str, monkeypatch) -> None:
    from unittest.mock import MagicMock

    from jobagent.baseline import agent_b
    from jobagent.llm.client import LLMClient
    from jobagent.llm.meter import Meter

    meter_path = tmp_path / "tokens.jsonl"
    sdk = MagicMock()
    sdk.chat.completions.create.return_value = MagicMock(
        usage=MagicMock(prompt_tokens=100, completion_tokens=50),
        choices=[MagicMock(message=MagicMock(content=_page_reply()))],
    )
    pricing = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}
    monkeypatch.setattr(agent_b, "Meter", lambda: Meter(path=meter_path, pricing=pricing))
    monkeypatch.setattr(agent_b, "LLMClient", lambda meter, run_id: LLMClient(meter=meter, run_id=run_id, sdk=sdk))
    code = agent_b.main([mock_url, "--mock", "--profile", str(config.TEST_PROFILE_PATH), "--run-id", "b-main"])
    assert code == 0
    row = json.loads((tmp_path / "manifests.jsonl").read_text().strip())
    assert (row["agent"], row["run_id"], row["ok"], row["job"]) == ("baseline_b", "b-main", True, mock_url)

"""Task 37: one bounded call for a dropdown the profile cannot answer (scripted SDK, fixture form)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from test_baseline_a import _script_client
from test_dropdown_fill import _picked

from jobagent import config
from jobagent.baseline.agent_a import BaselineA
from jobagent.browser.session import BrowserSession
from jobagent.matcher.ask_option import MAX_OPTIONS, make_ask_option, option_profile, parse_option
from jobagent.recorder import PlaybookBuilder
from jobagent.validation import ValidationError
from mock_ats.app import app as mock_app

OFFICE = "What is your preferred office location?*"
OPTIONS = ["New York, NY", "Menlo Park, CA", "Remote"]
PROFILE = config.load_profile(config.TEST_PROFILE_PATH)


@pytest.fixture(scope="module")
def dropdowns_url():
    server = uvicorn.Server(uvicorn.Config(mock_app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/dropdowns"
    server.should_exit = True
    thread.join(timeout=5)


def test_parse_option_accepts_only_a_live_option_or_null() -> None:
    assert parse_option('{"option": "Remote"}', OPTIONS) == "Remote"
    assert parse_option('```json\n{"option": "Remote"}\n```', OPTIONS) == "Remote"
    assert parse_option('{"option": null}', OPTIONS) is None
    with pytest.raises(ValidationError, match="V1"):
        parse_option('{"option": "Austin, TX"}', OPTIONS)  # invented: never used
    with pytest.raises(ValidationError, match="V1"):
        parse_option("Remote", OPTIONS)


def test_the_call_sees_no_sensitive_section_and_no_resume_path() -> None:
    seen = option_profile(PROFILE)
    assert set(seen) == {"standard", "facts", "history"}
    assert "resume_path" not in seen["standard"]


def test_an_invented_option_is_retried_once_then_fails(tmp_path: Path) -> None:
    client, sdk = _script_client(tmp_path, "ask", ['{"option": "Austin"}', '{"option": "Dallas"}'])
    ask = make_ask_option(client, PROFILE)
    with pytest.raises(ValidationError, match="V4"):
        ask(OFFICE, OPTIONS, None)
    assert sdk.chat.completions.create.call_count == 2  # one call + ONE retry (V4)
    retry = json.dumps(sdk.chat.completions.create.call_args_list[1].kwargs["messages"])
    assert "Austin" in retry and "not one of the live options" in retry


def test_a_long_list_is_never_sent(tmp_path: Path) -> None:
    client, sdk = _script_client(tmp_path, "ask-long", [])
    with pytest.raises(ValidationError, match="not sent"):
        make_ask_option(client, PROFILE)(OFFICE, [f"Option {n}" for n in range(MAX_OPTIONS + 1)], None)
    assert sdk.chat.completions.create.call_count == 0


def _run(tmp_path: Path, url: str, replies: list[str], builder=None):
    client, sdk = _script_client(tmp_path, "a-ask", replies)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = BaselineA(client=client, session=session, profile=PROFILE, run_id="a-ask", builder=builder)
        gate = agent.run(url)
        return gate, _picked(session), sdk


STEPS = [
    json.dumps({"action": "fill_text", "field": "First Name", "value": "Jordan"}),
    json.dumps({"action": "click", "field": "Submit application"}),
]


def test_baseline_a_asks_once_for_an_unknown_dropdown_and_records_it(tmp_path: Path, dropdowns_url) -> None:
    builder = PlaybookBuilder("pending")
    gate, picked, sdk = _run(tmp_path, dropdowns_url + "?extra=1", ['{"option": "Remote"}', *STEPS], builder)
    assert gate.ok, gate.failed_checks
    assert picked["question_office"] == "Remote"
    assert sdk.chat.completions.create.call_count == 3  # ONE call for the office question, then the two steps
    rows = [json.loads(line) for line in (tmp_path / "tokens.jsonl").read_text().splitlines()]
    assert [row["purpose"] for row in rows] == ["new-question", "step-decision", "step-decision"]
    asked = json.dumps(sdk.chat.completions.create.call_args_list[0].kwargs["messages"])
    assert "preferred office" in asked and "Menlo Park" in asked
    assert "Pronouns" not in asked and "they/them" not in asked  # no other dropdown, no sensitive value
    step = next(s for s in builder.build().steps if s.field == OFFICE)
    assert step.action == "select_option" and step.value == "Remote"  # replayed at 0 calls from now on


def test_an_abstention_leaves_the_dropdown_empty_and_named(tmp_path: Path, dropdowns_url) -> None:
    gate, picked, sdk = _run(tmp_path, dropdowns_url + "?extra=1", ['{"option": null}', STEPS[0]])
    assert not gate.ok
    assert f"field:{OFFICE}" in gate.failed_checks
    assert "question_office" not in picked
    assert sdk.chat.completions.create.call_count == 2  # never asked again in the same run

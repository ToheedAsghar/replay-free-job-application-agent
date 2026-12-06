"""Task 35: Baseline A and B fill custom dropdowns from the profile, by code, with no model call.

Fixture: mock `/dropdowns` (the six real Affirm questions renamed to Acme, an async location search, a hidden
phone-widget list). The SDK is scripted at the boundary; real headless chromium on localhost.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from test_baseline_a import _script_client

from jobagent import config
from jobagent.baseline.agent_a import BaselineA
from jobagent.baseline.agent_b import BaselineB
from jobagent.browser import combobox
from jobagent.browser.session import BrowserSession
from jobagent.recorder import PlaybookBuilder
from mock_ats.app import app as mock_app

SPONSORSHIP_CA = "Do you now, or will you in the future, require immigration sponsorship to work for Acme in Canada?*"
EXPECTED = {
    "country": "United States +1",
    "question_pronouns": "They/them/theirs",
    "question_sponsorship_ca": "Yes",  # by_country: the test profile needs sponsorship in Canada
    "question_region": "Illinois",
    "question_source": "Acme’s Career Site",  # the profile's fallback "Career site" maps by meaning
    "question_former": "I have not previously been employed at Acme",
    "question_ethnicity": "I don't wish to answer",  # a multi-select: "Prefer not to say" maps by meaning
    "question_location": "Springfield, Illinois, United States",  # optional: filled because the profile can
}
# no dropdown question or option reaches the model, nor a sensitive answer (V6); the profile's facts and
# standard section (city, region, country) are prompt data as before
NEVER_SENT = (
    "Pronouns",
    "Canadian Province",
    "previously been employed",
    "Career Site",
    "Location (City)",
    "They/them",
    "they/them",
    "Company career site",
)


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


def _picked(session: BrowserSession) -> dict[str, str]:
    return session.page.evaluate("() => ({...window.__picked})")


def _prompts(sdk) -> str:
    return json.dumps([call.kwargs["messages"] for call in sdk.chat.completions.create.call_args_list])


def test_baseline_a_fills_every_dropdown_from_the_profile_with_no_model_call(tmp_path: Path, dropdowns_url) -> None:
    script = [
        json.dumps({"action": "fill_text", "field": "First Name", "value": "Jordan"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, "a-dropdowns", script)
    builder = PlaybookBuilder("fixture")
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = BaselineA(
            client=client,
            session=session,
            profile=config.load_profile(config.TEST_PROFILE_PATH),
            run_id="a-dropdowns",
            builder=builder,
        )
        gate = agent.run(dropdowns_url)
        picked = _picked(session)
    assert gate.ok, gate.failed_checks
    assert picked == EXPECTED
    assert sdk.chat.completions.create.call_count == 2  # First Name + the Submit click: dropdowns cost nothing
    sent = _prompts(sdk)
    assert not [text for text in NEVER_SENT if text in sent]
    # every dropdown pick is a verified playbook step (V5), so replay can fill it at 0 calls (Task 36)
    steps = {step.field: step for step in builder.build().steps}
    assert steps[SPONSORSHIP_CA].action == "select_option" and steps[SPONSORSHIP_CA].value == "Yes"
    assert steps["Country*"].value == "United States +1"


def test_baseline_b_fills_every_dropdown_from_the_profile_with_no_model_call(tmp_path: Path, dropdowns_url) -> None:
    reply = json.dumps(
        [
            {"action": "fill_text", "field": "First Name", "value": "Jordan"},
            {"action": "click", "field": "Submit application"},
        ]
    )
    client, sdk = _script_client(tmp_path, "b-dropdowns", [reply])
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = BaselineB(
            client=client,
            session=session,
            profile=config.load_profile(config.TEST_PROFILE_PATH),
            run_id="b-dropdowns",
        )
        gate = agent.run(dropdowns_url)
        picked = _picked(session)
    assert gate.ok, gate.failed_checks
    assert picked == EXPECTED
    assert sdk.chat.completions.create.call_count == 1
    assert not [text for text in NEVER_SENT if text in _prompts(sdk)]


def test_a_dropdown_the_profile_cannot_answer_fails_by_name_and_is_never_asked(tmp_path: Path, dropdowns_url) -> None:
    profile = copy.deepcopy(config.load_profile(config.TEST_PROFILE_PATH))
    del profile["facts"]["sponsorship_needed"]["by_country"]  # the profile says nothing about Canada
    script = [
        json.dumps({"action": "fill_text", "field": "First Name", "value": "Jordan"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, sdk = _script_client(tmp_path, "a-no-canada", script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = BaselineA(client=client, session=session, profile=profile, run_id="a-no-canada")
        gate = agent.run(dropdowns_url)
        picked = _picked(session)
        assert combobox.read(session.page, {"selector": '[id="question_sponsorship_ca"]'}) == ""
    assert not gate.ok
    assert f"field:{SPONSORSHIP_CA}" in gate.failed_checks
    assert "question_sponsorship_ca" not in picked  # never the US answer by default
    assert picked["question_region"] == "Illinois"  # the others are still filled
    assert sdk.chat.completions.create.call_count == 1  # First Name; an unverified page is never submitted
    assert "in Canada" not in _prompts(sdk)  # the question is never shown to the model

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


# ── Task 36: record and replay ──


def _learn(tmp_path: Path, url: str):
    """A Baseline A learn run on the fixture, saved to a store: returns (store, family)."""
    from jobagent.baseline.agent_a import save_playbook
    from jobagent.recorder import PlaybookStore

    script = [
        json.dumps({"action": "fill_text", "field": "First Name", "value": "Jordan"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    client, _ = _script_client(tmp_path, "learn", script)
    builder = PlaybookBuilder("pending")
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = BaselineA(
            client=client,
            session=session,
            profile=config.load_profile(config.TEST_PROFILE_PATH),
            run_id="learn",
            builder=builder,
        )
        assert agent.run(url).ok
    store = PlaybookStore(root=tmp_path / "store")
    save_playbook(builder, store)
    return store, builder.ats_family


def _replay(store, family: str, url: str, ask_option=None):
    from jobagent.replay import FreeTextTemplates, ReplayExecutor

    profile = config.load_profile(config.TEST_PROFILE_PATH)
    with BrowserSession(expected_domain="127.0.0.1") as session:
        executor = ReplayExecutor(
            session=session,
            store=store,
            templates=FreeTextTemplates(profile["templates"]),
            profile=profile,
            context={"company": "Acme", "role": "Senior Engineer"},
            ask_option=ask_option,
        )
        result = executor.run(url, family=family)
        return result, _picked(session)


def test_replay_fills_learned_dropdowns_with_zero_calls_and_the_same_actions(tmp_path: Path, dropdowns_url) -> None:
    store, family = _learn(tmp_path, dropdowns_url)
    first, picked = _replay(store, family, dropdowns_url)
    second, _ = _replay(store, family, dropdowns_url)
    assert first.ok, (first.failed, first.unfilled)
    assert picked == EXPECTED
    assert first.actions == second.actions  # determinism: IDENTICAL action logs
    assert {a.source for a in first.actions if a.action == "select_option"} == {"playbook"}
    # the executor has no model client: a replay is zero-token by construction (no meter rows exist to count)


def test_replay_fills_a_dropdown_with_no_recorded_step_from_the_profile(tmp_path: Path, dropdowns_url) -> None:
    store, family = _learn(tmp_path, dropdowns_url)
    playbook = store.load(family)
    playbook.steps = [step for step in playbook.steps if step.field != "Pronouns *"]
    store.save(playbook)
    result, picked = _replay(store, family, dropdowns_url)
    assert result.ok, (result.failed, result.unfilled)
    assert picked["question_pronouns"] == "They/them/theirs"
    pronouns = next(a for a in result.actions if a.field == "Pronouns *")
    assert pronouns.source == "profile"


# ── Task 37: one bounded call for a dropdown the profile cannot answer, saved for the next replay ──

OFFICE = "What is your preferred office location?*"


def test_replay_asks_once_for_an_unknown_dropdown_then_reuses_the_saved_answer(tmp_path: Path, dropdowns_url) -> None:
    store, family = _learn(tmp_path, dropdowns_url)  # learned on the page without the office question
    asked: list[tuple[str, list[str], str | None]] = []

    def ask_option(question: str, options: list[str], hint: str | None) -> str | None:
        asked.append((question, list(options), hint))
        return "Remote"

    first, picked = _replay(store, family, dropdowns_url + "?extra=1", ask_option)
    assert first.ok, (first.failed, first.unfilled)
    assert picked["question_office"] == "Remote"
    assert asked == [(OFFICE, ["New York, NY", "Menlo Park, CA", "Remote"], None)]  # one call, live options only
    assert next(a for a in first.actions if a.field == OFFICE).source == "asked"

    second, picked = _replay(store, family, dropdowns_url + "?extra=1", ask_option)
    assert second.ok and picked["question_office"] == "Remote"
    assert len(asked) == 1  # V5: saved after the read-back, so the next replay is free
    assert next(a for a in second.actions if a.field == OFFICE).source == "saved"


def test_replay_reports_an_unknown_dropdown_unfilled_when_the_model_abstains(tmp_path: Path, dropdowns_url) -> None:
    store, family = _learn(tmp_path, dropdowns_url)
    result, picked = _replay(store, family, dropdowns_url + "?extra=1", lambda question, options, hint: None)
    assert not result.ok
    assert OFFICE in result.unfilled
    assert "question_office" not in picked
    assert store.load_answers(config.profile_fingerprint(config.load_profile(config.TEST_PROFILE_PATH))) == {}


def test_replay_never_asks_about_a_sensitive_dropdown(tmp_path: Path, dropdowns_url) -> None:
    from jobagent.replay import FreeTextTemplates, ReplayExecutor

    store, family = _learn(tmp_path, dropdowns_url)
    profile = copy.deepcopy(config.load_profile(config.TEST_PROFILE_PATH))
    profile["sensitive"]["race"] = "Martian"  # no live option means it: V6 says never ask, whatever the options
    playbook = store.load(family)
    playbook.steps = [step for step in playbook.steps if "ethnicit" not in step.field]
    playbook.profile_id = config.profile_fingerprint(profile)  # the same learn, stamped for this profile
    store.save(playbook)
    asked: list[str] = []
    with BrowserSession(expected_domain="127.0.0.1") as session:
        executor = ReplayExecutor(
            session=session,
            store=store,
            templates=FreeTextTemplates(profile["templates"]),
            profile=profile,
            context={"company": "Acme", "role": "Senior Engineer"},
            ask_option=lambda question, options, hint: asked.append(question) or options[0],
        )
        result = executor.run(dropdowns_url, family=family)
        picked = _picked(session)
    assert asked == []
    assert not result.ok and "question_ethnicity" not in picked

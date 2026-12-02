"""Replay tests — zero-LLM playbook replay, template answers, honest fall-through.

Rule citations: specs/validation.md V2 (read-back after every replayed action).
Determinism and 0-token replay are Phase 2 exit-check mechanics (docs/plan.md).
"""

from __future__ import annotations

import inspect
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import jobagent.replay.executor as executor_module
from jobagent.browser.session import BrowserSession
from jobagent.config import load_profile
from jobagent.recorder import PlaybookBuilder, PlaybookStore, SelectorStrategy, ats_family
from jobagent.replay import FreeTextTemplates, ReplayExecutor

PAGE = """<!doctype html><html><body><form>
  <label for="full_name">Full name</label>
  <input id="full_name" name="full_name" type="text" aria-required="true">
  <label for="email">Email</label>
  <input id="email" name="email" type="text" aria-required="true">
  <label for="resume">Resume</label>
  <input id="resume" name="resume" type="file" aria-required="true">
  <label for="auth">Authorized?</label>
  <select id="auth" name="auth" aria-required="true"><option>Yes</option><option>No</option></select>
  <fieldset>
    <legend>Relocate?</legend>
    <label><input type="radio" name="relocate" value="Yes" required> Yes</label>
    <label><input type="radio" name="relocate" value="No"> No</label>
  </fieldset>
  <label for="custom_q">What is your favorite color?</label>
  <input id="custom_q" name="custom_q" type="text" aria-required="true">
  <label for="why">Why do you want to work here?</label>
  <textarea id="why" name="why" aria-required="true"></textarea>
  <button type="submit">Submit application</button>
</form></body></html>"""


@pytest.fixture
def form_url(tmp_path: Path):
    (tmp_path / "index.html").write_text(PAGE, encoding="utf-8")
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


def _recorded_playbook(url: str, resume: Path) -> tuple[str, dict]:
    """Build the playbook a recorded run would produce for the test form."""
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.goto(url)
        snapshot = session.snapshot()
    family = ats_family(url, snapshot)
    builder = PlaybookBuilder(family)
    steps = [
        ("Full name", "fill_text", "Jordan Example", '[id="full_name"]', "css"),
        ("Email", "fill_text", "jordan.example@example.com", '[id="email"]', "css"),
        ("Resume", "upload_file", str(resume), '[id="resume"]', "css"),
        ("Authorized?", "select_option", "Yes", '[id="auth"]', "css"),
        ("Relocate?", "check", "Yes", '[name="relocate"][value="Yes"]', "name"),
    ]
    for field, action, value, selector, selector_type in steps:
        builder.record_success(
            field=field,
            action=action,
            value=value,
            selector=selector,
            selector_type=selector_type,
            verified=True,
        )
    return family, builder.build()


@pytest.fixture
def store_with_playbook(tmp_path: Path, form_url: str) -> tuple[PlaybookStore, str]:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    family, playbook = _recorded_playbook(form_url, resume)
    store = PlaybookStore(root=tmp_path / "store")
    store.save(playbook)
    return store, family


def _templates() -> FreeTextTemplates:
    return FreeTextTemplates(load_profile()["templates"])


def _executor(session: BrowserSession, store: PlaybookStore, **kwargs) -> ReplayExecutor:
    context = {"role": "Software Engineer", "company": "Acme"}
    return ReplayExecutor(session=session, store=store, templates=_templates(), context=context, **kwargs)


def test_replay_fills_learned_and_template_fields_with_zero_llm(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    store, family = store_with_playbook

    def matcher(question: str) -> str | None:
        return "Blue" if "favorite color" in question.casefold() else None

    session = sessions(expected_domain="127.0.0.1")
    result = _executor(session, store, matcher=matcher).run(form_url)

    assert result.ok, (result.failed, result.unfilled)
    assert result.ats_family == family
    # learned fields replayed from the playbook; new fields answered by code paths
    sources = {action.source for action in result.actions}
    assert sources == {"playbook", "template", "matcher"}
    by_field = {action.field: action for action in result.actions}
    assert by_field["Full name"].value == "Jordan Example"
    assert by_field["Authorized?"].value == "Yes"
    assert by_field["Relocate?"].value == "Yes"
    # template answer is rendered from profile + context, not AI
    assert by_field["Why do you want to work here?"].source == "template"
    assert "Acme" in by_field["Why do you want to work here?"].value
    # zero LLM by construction: the executor module imports neither the client nor the SDK,
    # and ReplayExecutor takes no LLMClient — meter rows cannot be produced by replay
    source = inspect.getsource(executor_module)
    assert "jobagent.llm" not in source and "openai" not in source
    assert not hasattr(result, "client")
    # the page is actually filled (read-back truth, not just the log)
    assert session.page.input_value("#full_name") == "Jordan Example"
    assert session.page.input_value("#custom_q") == "Blue"


def test_replay_is_deterministic_across_runs(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    store, _ = store_with_playbook
    # sequential sessions: Playwright's sync API runs one instance per thread
    session_one = sessions(expected_domain="127.0.0.1")
    first = _executor(session_one, store).run(form_url)
    session_one.close()
    session_two = sessions(expected_domain="127.0.0.1")
    second = _executor(session_two, store).run(form_url)
    assert first == second  # identical intent/value action logs, failed, and unfilled


def test_replay_reports_failed_selector_without_silent_skip(sessions, form_url: str, tmp_path: Path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    family, playbook = _recorded_playbook(form_url, resume)
    # break the Email strategy: nothing on the page matches
    email_step = next(step for step in playbook.steps if step.field == "Email")
    email_step.strategies = [SelectorStrategy("css", '[id="email_typo"]', 7)]
    store = PlaybookStore(root=tmp_path / "store")
    store.save(playbook)

    result = _executor(sessions(expected_domain="127.0.0.1"), store).run(form_url)
    assert not result.ok
    assert len(result.failed) == 1
    assert "Email" in result.failed[0] and "email_typo" in result.failed[0]
    # every other field still replayed — one failure doesn't abort the run
    assert {a.field for a in result.actions} >= {"Full name", "Resume", "Authorized?", "Relocate?"}


def test_replay_falls_through_to_unfilled_when_no_matcher(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    store, _ = store_with_playbook
    result = _executor(sessions(expected_domain="127.0.0.1"), store).run(form_url)
    assert not result.ok
    assert result.unfilled == ("What is your favorite color?",)  # honest report, no silent skip
    assert "Why do you want to work here?" not in result.unfilled  # template handled it


def test_replay_without_playbook_fails_with_family_report(sessions, form_url: str, tmp_path: Path) -> None:
    store = PlaybookStore(root=tmp_path / "empty-store")
    result = _executor(sessions(expected_domain="127.0.0.1"), store).run(form_url)
    assert not result.ok
    assert any("no playbook" in entry for entry in result.failed)


def test_free_text_templates_render_or_decline() -> None:
    templates = FreeTextTemplates(load_profile()["templates"])
    context = {"role": "Engineer", "company": "Acme"}
    # matches and renders with context
    assert "Acme" in str(templates.answer_for("Why do you want to work here?", context))
    assert "Engineer" in str(templates.answer_for("Why this role?", context))
    # missing context → cannot render → None (caller reports honestly, never a broken string)
    assert templates.answer_for("Why this role?", {}) is None
    # no marker → None
    assert templates.answer_for("Describe your greatest weakness", context) is None

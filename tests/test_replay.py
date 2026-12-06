"""Replay tests — zero-LLM playbook replay, template answers, honest fall-through.

Rule citations: specs/validation.md V2 (read-back after every replayed action).
Determinism and 0-token replay are Phase 2 exit-check mechanics (docs/plan.md).
"""

from __future__ import annotations

import inspect
import json
import logging
import threading
from dataclasses import replace
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import jobagent.replay.executor as executor_module
from jobagent.browser.session import BrowserSession
from jobagent.config import TEST_PROFILE_PATH, load_profile, profile_fingerprint
from jobagent.recorder import PlaybookBuilder, PlaybookStore, SelectorStrategy, ats_family
from jobagent.replay import FreeTextTemplates, ReplayExecutor

TEST_PROFILE_ID = profile_fingerprint(load_profile(TEST_PROFILE_PATH))
TEST_PRICING = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}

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
    <label><input type="radio" name="relocate" value="1" required> Yes</label>
    <label><input type="radio" name="relocate" value="0"> No</label>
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
    builder = PlaybookBuilder(family, TEST_PROFILE_ID)
    steps = [
        ("Full name", "fill_text", "Jordan Example", '[id="full_name"]', "css"),
        ("Email", "fill_text", "jordan.example@example.com", '[id="email"]', "css"),
        ("Resume", "upload_file", str(resume), '[id="resume"]', "css"),
        ("Authorized?", "select_option", "Yes", '[id="auth"]', "css"),
        ("Relocate?", "check", "Yes", '[name="relocate"]', "name"),  # group-level, value is the label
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
    return FreeTextTemplates(load_profile(TEST_PROFILE_PATH)["templates"])


def _executor(session: BrowserSession, store: PlaybookStore, **kwargs) -> ReplayExecutor:
    context = {"role": "Software Engineer", "company": "Acme"}
    profile = load_profile(TEST_PROFILE_PATH)
    return ReplayExecutor(
        session=session, store=store, templates=_templates(), profile=profile, context=context, **kwargs
    )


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
    # label "Yes" resolved to the DOM value="1" and the correct option is checked
    assert session.page.locator('[name="relocate"][value="1"]').is_checked()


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


def _served(tmp_path: Path, html: str) -> tuple[ThreadingHTTPServer, str]:
    """Serve one HTML page from tmp_path on an ephemeral port (test-local only)."""
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/index.html"


def test_replay_dead_strategy_heals_when_field_locatable(sessions, form_url: str, tmp_path: Path, caplog) -> None:
    """Rung (b)(i): a dead recorded strategy heals via the entry's own fresh-snapshot
    selector — logged as a heal, never a silent skip, zero LLM calls."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    family, playbook = _recorded_playbook(form_url, resume)
    # break the Email strategy: nothing on the page matches
    email_step = next(step for step in playbook.steps if step.field == "Email")
    email_step.strategies = [SelectorStrategy("css", '[id="email_typo"]', 7)]
    store = PlaybookStore(root=tmp_path / "store")
    store.save(playbook)

    session = sessions(expected_domain="127.0.0.1")
    with caplog.at_level(logging.WARNING, logger="jobagent.replay.executor"):
        result = _executor(session, store).run(form_url)
    # healed: the field filled from the playbook value via the entry's own selector
    assert session.page.input_value("#email") == "jordan.example@example.com"
    assert any("heal" in record.message and "Email" in record.message for record in caplog.records)
    # no failure for Email — and every other field still replayed
    assert result.failed == ()
    assert {a.field for a in result.actions} >= {"Full name", "Email", "Resume", "Authorized?", "Relocate?"}


def test_replay_unlocatable_field_reports_failed_selector(sessions, tmp_path: Path, caplog) -> None:
    """Rung (b) honest failure: a matched entry with an AMBIGUOUS selector (duplicate
    names, no id) and no label/aria text to re-locate by, whose recorded strategies
    miss — all three conditions asserted so this can never silently become a heal
    case. The failure names the selectors tried (no silent skips)."""
    page = """<!doctype html><html><body><form>
      <input name="email" type="text">
      <input name="email" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _served(tmp_path, page)
    try:
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            family = ats_family(url, session.snapshot())
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="email",
            action="fill_text",
            value="jordan@example.com",
            selector='[id="email_typo"]',
            selector_type="css",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        session = sessions(expected_domain="127.0.0.1")
        with caplog.at_level(logging.WARNING, logger="jobagent.replay.executor"):
            result = _executor(session, store).run(url)
        # condition 1: ambiguous entry selector — duplicate names, no id
        assert session.page.locator('input[name="email"]').count() == 2
        assert session.page.locator('input[name="email"][id]').count() == 0
        # condition 2: no label / aria-label text for rung (b)(ii) to re-locate by
        assert session.page.locator("label").count() == 0
        assert session.page.locator("[aria-label]").count() == 0
        # condition 3: the recorded strategy misses
        assert session.page.locator('[id="email_typo"]').count() == 0
        # honest failure naming what was tried — never healed, never skipped
        assert len(result.failed) == 1
        assert "email" in result.failed[0] and "email_typo" in result.failed[0]
        assert not any("heal" in record.message for record in caplog.records)
        assert session.page.locator('input[name="email"]').first.input_value() == ""
    finally:
        server.shutdown()


def test_replay_label_text_relocate_heals_ambiguous_anchor(sessions, tmp_path: Path, caplog) -> None:
    """Rung (b)(ii) exact arm: with an ambiguous anchor (duplicate names, no id) the
    wrapping label's text re-locates the field — own-uniqueness only, and the matched
    entry's element is the one filled (sibling untouched)."""
    page = """<!doctype html><html><body><form>
      <label>Work email <input name="email" type="text"></label>
      <label>Backup email <input name="email" type="text"></label>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _served(tmp_path, page)
    try:
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            family = ats_family(url, session.snapshot())
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Work email",
            action="fill_text",
            value="jordan@example.com",
            selector='[name="email"]',
            selector_type="name",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        session = sessions(expected_domain="127.0.0.1")
        with caplog.at_level(logging.WARNING, logger="jobagent.replay.executor"):
            result = _executor(session, store).run(url)
        inputs = session.page.locator('input[name="email"]')
        assert inputs.first.input_value() == "jordan@example.com"  # matched entry filled
        assert inputs.nth(1).input_value() == ""  # sibling untouched
        assert any("heal" in record.message and "Work email" in record.message for record in caplog.records)
        assert result.ok, (result.failed, result.unfilled)
    finally:
        server.shutdown()


def test_replay_falls_through_to_unfilled_when_no_matcher(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    store, _ = store_with_playbook
    result = _executor(sessions(expected_domain="127.0.0.1"), store).run(form_url)
    assert not result.ok
    assert result.unfilled == ("What is your favorite color?",)  # honest report, no silent skip
    assert "Why do you want to work here?" not in result.unfilled  # template handled it


def test_replay_matcher_failure_fails_one_field_not_the_run(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    """A V4-exhausted AI answer (matcher raises) fails THAT field — the run completes."""
    from jobagent.validation import ValidationError

    store, _ = store_with_playbook

    def matcher(question: str) -> str | None:
        raise ValidationError("V1", "response is not valid JSON")

    result = _executor(sessions(expected_domain="127.0.0.1"), store, matcher=matcher).run(form_url)
    assert not result.ok
    assert any("What is your favorite color?" in entry and "V1" in entry for entry in result.failed)
    # every other field still replayed — one bad answer never aborts the run
    assert {a.field for a in result.actions} >= {"Full name", "Email", "Resume", "Authorized?", "Relocate?"}


def test_replay_run_limit_stops_whole_run_from_matcher(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    """V8: a run limit raised inside the matcher propagates out of run() — a run
    stop is never demoted to a per-field failure."""
    from jobagent.validation.retry import RunLimitExceeded

    store, _ = store_with_playbook

    def matcher(question: str) -> str | None:
        raise RunLimitExceeded("token cap", observed=999, limit=100)

    with pytest.raises(RunLimitExceeded) as excinfo:
        _executor(sessions(expected_domain="127.0.0.1"), store, matcher=matcher).run(form_url)
    assert excinfo.value.check == "token cap"


def test_replay_without_playbook_fails_with_family_report(sessions, form_url: str, tmp_path: Path) -> None:
    store = PlaybookStore(root=tmp_path / "empty-store")
    result = _executor(sessions(expected_domain="127.0.0.1"), store).run(form_url)
    assert not result.ok
    assert any("no playbook" in entry for entry in result.failed)


def test_replay_stale_sibling_strategy_fills_matched_entry_not_sibling(sessions, tmp_path: Path) -> None:
    """Poisoned playbook (learn-time key drift): the recorded selector points at the
    cover-letter SIBLING of the matched entry. Replay must fill the matched entry's
    own element (fresh-snapshot truth), never the sibling (observed on affirm)."""
    page = """<!doctype html><html><body><form>
      <label for="resume">Attach</label>
      <input id="resume" name="resume" type="file" aria-required="true">
      <label for="cover_letter">Attach</label>
      <input id="cover_letter" name="cover_letter" type="file">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        resume = tmp_path / "resume.pdf"
        resume.write_bytes(b"%PDF-1.4")
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            family = ats_family(url, session.snapshot())
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(  # recorded against the sibling — the drift the exit check found
            field="Attach",
            action="upload_file",
            value=str(resume),
            selector='[id="cover_letter"]',
            selector_type="css",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        session = sessions(expected_domain="127.0.0.1")
        result = _executor(session, store).run(url)
        assert result.ok, (result.failed, result.unfilled)
        assert session.page.input_value("#resume").endswith("resume.pdf")  # matched entry filled
        assert session.page.input_value("#cover_letter") == ""  # sibling never touched
    finally:
        server.shutdown()


def test_resolve_strategies_skips_stale_sibling_for_valid_later_candidate(sessions, tmp_path: Path) -> None:
    """A stale (wrong-element) candidate is skipped; the NEXT valid candidate wins
    before any anchor fallback is considered."""
    page = """<!doctype html><html><body><form>
      <label for="resume">Attach</label>
      <input id="resume" name="resume" type="file">
      <label for="cover_letter">Attach</label>
      <input id="cover_letter" name="cover_letter" type="file">
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        session = sessions(expected_domain="127.0.0.1")
        session.goto(url)
        strategies = [
            SelectorStrategy("css", '[id="cover_letter"]', 7),  # stale sibling (higher count, would win naively)
            SelectorStrategy("css", '[id="resume"]', 1),  # valid — must be selected
        ]
        strategy, stale_seen = ReplayExecutor._resolve_strategies(session.page, strategies, anchor='[id="resume"]')
        assert strategy is not None
        assert strategy.selector == '[id="resume"]'  # skipped the stale one, no anchor fallback needed
        assert stale_seen is False  # a valid candidate was found — no fallback signal
    finally:
        server.shutdown()


def test_replay_upload_tolerates_transient_input_detach(sessions, tmp_path: Path) -> None:
    """Greenhouse re-renders on upload: the file input detaches, then re-attaches with
    the value (observed on job-boards.greenhouse.io/affirm). V2 must read the settled
    page — a page wait, not an AI retry (V4 untouched)."""
    page = """<!doctype html><html><body><form>
      <label for="resume">Resume</label>
      <input id="resume" name="resume" type="file" aria-required="true">
      <button type="submit">Submit application</button>
    </form>
    <script>
    document.getElementById('resume').addEventListener('change', function () {
      const el = this, parent = el.parentElement;
      parent.removeChild(el);  // React-style unmount right after selection
      setTimeout(function () { parent.appendChild(el); }, 300);  // same node re-attaches with the value
    });
    </script></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        resume = tmp_path / "resume.pdf"
        resume.write_bytes(b"%PDF-1.4")
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            family = ats_family(url, session.snapshot())
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Resume",
            action="upload_file",
            value=str(resume),
            selector='[id="resume"]',
            selector_type="css",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        session = sessions(expected_domain="127.0.0.1")
        result = _executor(session, store).run(url)
        assert result.ok, (result.failed, result.unfilled)
        assert any(a.field == "Resume" and a.action == "upload_file" for a in result.actions)
        assert session.page.input_value("#resume").endswith("resume.pdf")  # read-back truth
    finally:
        server.shutdown()


def test_free_text_templates_render_or_decline() -> None:
    templates = FreeTextTemplates(load_profile(TEST_PROFILE_PATH)["templates"])
    context = {"role": "Engineer", "company": "Acme"}
    # matches and renders with context
    assert "Acme" in str(templates.answer_for("Why do you want to work here?", context))
    assert "Engineer" in str(templates.answer_for("Why this role?", context))
    # missing context → cannot render → None (caller reports honestly, never a broken string)
    assert templates.answer_for("Why this role?", {}) is None
    # no marker → None
    assert templates.answer_for("Describe your greatest weakness", context) is None


def test_replay_name_id_fallback_fills_matched_key_without_overwrite(sessions, tmp_path: Path) -> None:
    """Playbook key ("email") ≠ page key ("Work Email"): fill once, never re-fill."""
    page = """<!doctype html><html><body><form>
      <label for="e">Work Email</label>
      <input id="e" name="email" type="text" aria-required="true">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            snapshot = session.snapshot()
        family = ats_family(url, snapshot)
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="email",  # name-keyed in the playbook…
            action="fill_text",
            value="x@y.z",
            selector='[name="email"]',
            selector_type="name",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        # a greedy matcher must NOT overwrite the playbook-filled field
        session = sessions(expected_domain="127.0.0.1")
        result = ReplayExecutor(
            profile=load_profile(TEST_PROFILE_PATH),
            session=session,
            store=store,
            templates=_templates(),
            context={"role": "R", "company": "C"},
            matcher=lambda question: "OVERWRITE",
        ).run(url)
        assert result.ok, (result.failed, result.unfilled)
        assert "Work Email" not in result.unfilled  # matched key is tracked as filled
        assert session.page.input_value("#e") == "x@y.z"  # not clobbered by the matcher
        assert result.actions[0].field == "Work Email"  # log carries the page's key
    finally:
        server.shutdown()


def test_replay_ambiguous_strategy_falls_through_to_unique_one(sessions, form_url: str, tmp_path: Path) -> None:
    """Strategy #1 matching several elements must not win over a unique strategy #2."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    family, playbook = _recorded_playbook(form_url, resume)
    full_name = next(step for step in playbook.steps if step.field == "Full name")
    full_name.strategies = [
        SelectorStrategy("css", '[type="text"]', 9),  # matches several inputs on the page
        SelectorStrategy("css", '[id="full_name"]', 1),  # unique — must be the one used
    ]
    store = PlaybookStore(root=tmp_path / "store")
    store.save(playbook)

    session = sessions(expected_domain="127.0.0.1")
    result = _executor(session, store, matcher=lambda q: "Blue").run(form_url)
    assert result.ok, (result.failed, result.unfilled)
    assert session.page.input_value("#full_name") == "Jordan Example"


def test_replay_final_read_back_refills_a_field_the_upload_wiped(sessions, tmp_path: Path, caplog) -> None:
    """A page-side clobber after a fill (auto-fill after upload) is caught by the final V2 pass, re-filled once
    (uploads first), and the page is re-read: the run is ok only because the value really holds. A page that
    keeps wiping still fails — see tests/test_replay_settle.py."""
    page = """<!doctype html><html><body><form>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text" aria-required="true">
      <label for="resume">Resume</label>
      <input id="resume" name="resume" type="file" aria-required="true"
             onchange="document.getElementById('full_name').value=''">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        resume = tmp_path / "resume.pdf"
        resume.write_bytes(b"%PDF-1.4")
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            snapshot = session.snapshot()
        family = ats_family(url, snapshot)
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        # fill first, upload second — the upload wipes Full name on this page
        builder.record_success(
            field="Full name",
            action="fill_text",
            value="Jordan Example",
            selector='[id="full_name"]',
            selector_type="css",
            verified=True,
        )
        builder.record_success(
            field="Resume",
            action="upload_file",
            value=str(resume),
            selector='[id="resume"]',
            selector_type="css",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        session = sessions(expected_domain="127.0.0.1")
        with caplog.at_level("WARNING", logger="jobagent.replay.executor"):
            result = _executor(session, store).run(url)
        assert result.ok, result.failed
        assert "re-filled 'Full name'" in caplog.text
        assert session.page.input_value("#full_name") == "Jordan Example"
    finally:
        server.shutdown()


def test_free_text_templates_decline_blank_context_values() -> None:
    templates = FreeTextTemplates(load_profile(TEST_PROFILE_PATH)["templates"])
    # template renders, but the used value is blank → None, never "I want to join  because…"
    assert templates.answer_for("Why do you want to work here?", {"company": ""}) is None
    assert templates.answer_for("Why this role?", {"role": " "}) is None


def test_replay_falls_through_for_select_and_radio_via_matcher(sessions, tmp_path: Path) -> None:
    """Task 10 AC: required select/radio fields route through the matcher (widened loop)."""
    page = """<!doctype html><html><body><form>
      <label for="q1">Custom question one?</label>
      <select id="q1" name="q1" aria-required="true"><option>Yes</option><option>No</option></select>
      <fieldset>
        <legend>Custom question two?</legend>
        <label><input type="radio" name="cq2" value="Yes" required> Yes</label>
        <label><input type="radio" name="cq2" value="No"> No</label>
      </fieldset>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            family = ats_family(url, session.snapshot())
        # empty playbook for this family: everything must come from the matcher
        store = PlaybookStore(root=tmp_path / "store")
        store.save(PlaybookBuilder(family, TEST_PROFILE_ID).build())

        session = sessions(expected_domain="127.0.0.1")
        result = _executor(session, store, matcher=lambda q: "Yes").run(url)
        assert result.ok, (result.failed, result.unfilled)
        assert session.page.locator("#q1").input_value() == "Yes"  # select filled (read, not re-set)
        assert session.page.locator('[name="cq2"][value="Yes"]').is_checked()  # radio filled
        assert {a.source for a in result.actions} == {"matcher"}
        assert {a.action for a in result.actions} == {"select_option", "check"}
    finally:
        server.shutdown()


def test_replay_checkbox_unrecognized_answer_fails_not_unchecks(sessions, tmp_path: Path) -> None:
    """A checkbox answer that is neither truthy nor falsy must fail — never silently uncheck."""
    page = """<!doctype html><html><body><form>
      <label><input id="terms" name="terms" type="checkbox" aria-required="true"> I agree to the terms</label>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        with BrowserSession(expected_domain="127.0.0.1") as session:
            session.goto(url)
            family = ats_family(url, session.snapshot())
        store = PlaybookStore(root=tmp_path / "store")
        store.save(PlaybookBuilder(family, TEST_PROFILE_ID).build())

        session = sessions(expected_domain="127.0.0.1")
        result = _executor(session, store, matcher=lambda q: "Prefer not to say").run(url)
        assert not result.ok
        assert any("check/uncheck" in entry or "V7" in entry for entry in result.failed)
        assert not session.page.is_checked("#terms")  # never silently unchecked
    finally:
        server.shutdown()


# ── exit-check prep: replay runner (python -m jobagent.replay) ──


def test_replay_ask_messages_include_feedback_and_exclude_sensitive() -> None:
    """V4 retry feedback reaches the prompt; V6 sensitive answers never do (V6)."""
    from jobagent.replay.runner import _ask_messages

    profile = load_profile(TEST_PROFILE_PATH)
    plain = _ask_messages("Describe your greatest failure", profile)[0]["content"]
    assert "Describe your greatest failure" in plain
    assert "Previous attempt failed" not in plain

    retried = _ask_messages("Describe your greatest failure", profile, feedback="V1: response is not valid JSON")[0][
        "content"
    ]
    assert "Previous attempt failed" in retried
    assert "V1: response is not valid JSON" in retried  # the concrete error feeds the retry

    # V6: every distinctive sensitive value stays out of the prompt, feedback or not
    # (short generic values like "No" are skipped — they cannot be asserted absent in free text)
    distinctive = {str(v) for v in profile["sensitive"].values() if len(str(v)) > 3}
    for content in (plain, retried):
        for value in distinctive:
            assert value not in content


def _profile_beside(folder: Path) -> Path:
    """The test profile copied next to a tmp resume, so replay may upload that file."""
    path = folder / "profile.json"
    path.write_text(TEST_PROFILE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    return path


def test_replay_runner_twice_and_identical(tmp_path: Path, form_url: str, capsys) -> None:
    """python -m jobagent.replay: two runs, 0 meter rows, IDENTICAL logs."""
    from jobagent.replay.__main__ import main as replay_main

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    family, playbook = _recorded_playbook(form_url, resume)
    store_root = tmp_path / "store"
    store = PlaybookStore(root=store_root)
    store.save(playbook)
    # the custom question is already known — replay stays at 0 calls and fully ok
    store.save_answer(
        question="What is your favorite color?",
        raw='{"action": "fill_text", "field": "What is your favorite color?", "value": "Blue"}',
        fields=["What is your favorite color?"],
        profile_id=TEST_PROFILE_ID,
    )

    code = replay_main(
        [form_url, "--store-root", str(store_root), "--no-ask", "--role", "Engineer", "--company", "Acme"]
        + ["--profile", str(_profile_beside(tmp_path))]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "REPLAY DETERMINISM: IDENTICAL" in out
    assert "LLM calls during replay: 0" in out
    assert f"ats_family: {family}" in out


# ── Task 14: a learned field step never routes onto a button key (hard-break collision) ──


def test_match_entry_never_routes_a_field_step_onto_a_button() -> None:
    """Hard break: the file field is 'Attach (v2)' but the unchanged 'Attach' button keeps the old text.

    The learned 'Attach' upload step must NOT match that button (it cannot drive it);
    it stays unmatched so rung (c) can pair it with the real file field.
    """
    index = {
        "Attach": {"kind": "button", "required": False, "selector": '[id="b1"]', "name": "", "id": "b1"},
        "Attach (v2)": {
            "kind": "file",
            "required": False,
            "selector": '[id="resume"]',
            "name": "resume",
            "id": "resume",
        },
    }
    assert ReplayExecutor._match_entry("Attach", index) is None
    # ordinary exact and name/id routing still works for real fields
    index["First Name (v2)"] = {"kind": "text", "required": True, "selector": '[id="fn"]', "name": "fn", "id": "fn"}
    assert ReplayExecutor._match_entry("First Name (v2)", index)[0] == "First Name (v2)"
    assert ReplayExecutor._match_entry("fn", index)[0] == "First Name (v2)"


# ── Task 14: --family pins the playbook key (broken-flow demo) ──


def test_replay_family_override_pins_the_playbook_key(sessions, form_url: str, tmp_path: Path) -> None:
    """ReplayExecutor.run(family=...) routes to the pinned playbook, not the page's own fingerprint."""
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    _, playbook = _recorded_playbook(form_url, resume)
    store = PlaybookStore(root=tmp_path / "store")
    pinned = "learned-family"
    store.save(replace(playbook, ats_family=pinned))

    session = sessions(expected_domain="127.0.0.1")

    def matcher(question: str) -> str | None:
        return "Blue" if "favorite color" in question.casefold() else None

    # pin: the saved key is found and filled even though the page fingerprints differently
    result = _executor(session, store, matcher=matcher).run(form_url, family=pinned)
    assert result.ok, (result.failed, result.unfilled)
    assert result.ats_family == pinned
    assert any(action.field == "Full name" for action in result.actions)

    # no pin: the computed family has no playbook → honest failure
    result = _executor(session, store, matcher=matcher).run(form_url)
    assert not result.ok
    assert result.ats_family != pinned
    assert any("no playbook" in problem for problem in result.failed)


def test_replay_runner_family_flag_passes_the_override(tmp_path: Path, form_url: str, capsys) -> None:
    """python -m jobagent.replay --family NAME loads that playbook even for a differently-keyed page."""
    from jobagent.replay.__main__ import main as replay_main

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    _, playbook = _recorded_playbook(form_url, resume)
    store_root = tmp_path / "store"
    store = PlaybookStore(root=store_root)
    pinned = "learned-family"
    store.save(replace(playbook, ats_family=pinned))
    store.save_answer(
        question="What is your favorite color?",
        raw='{"action": "fill_text", "field": "What is your favorite color?", "value": "Blue"}',
        fields=["What is your favorite color?"],
        profile_id=TEST_PROFILE_ID,
    )

    code = replay_main(
        [
            form_url,
            "--store-root",
            str(store_root),
            "--no-ask",
            "--family",
            pinned,
            "--role",
            "Engineer",
            "--company",
            "Acme",
            "--profile",
            str(_profile_beside(tmp_path)),
        ]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert f"ats_family: {pinned}" in out
    assert "REPLAY DETERMINISM: IDENTICAL" in out
    assert "LLM calls during replay: 0" in out


# ── review round: cross-company transfer, runner roundtrip, persistence safety ──


TRANSFER_A = """<!doctype html><html><body><form>
  <label for="alpha">Full name</label>
  <input id="alpha" name="shared_name" aria-label="Full name" type="text" aria-required="true">
  <fieldset>
    <legend>Relocate?</legend>
    <label><input type="radio" name="relocate" value="1" required> Yes</label>
    <label><input type="radio" name="relocate" value="0"> No</label>
  </fieldset>
  <button type="submit">Submit application</button>
</form></body></html>"""

TRANSFER_B = """<!doctype html><html><body><form>
  <label for="beta">Full name</label>
  <input id="beta" name="shared_name" aria-label="Full name" type="text" aria-required="true">
  <fieldset>
    <legend>Relocate?</legend>
    <label><input type="radio" name="relocate" value="true" required> Yes</label>
    <label><input type="radio" name="relocate" value="false"> No</label>
  </fieldset>
  <button type="submit">Submit application</button>
</form></body></html>"""


def _serve(tmp_path: Path, page: str) -> tuple[str, ThreadingHTTPServer]:
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}/index.html", server


def test_learned_playbook_transfers_across_companies(tmp_path: Path, sessions) -> None:
    """Learn on company A (value="1"), replay on company B (value="true", different ids)."""
    from unittest.mock import MagicMock

    from jobagent.baseline.agent_a import BaselineA
    from jobagent.llm.client import LLMClient
    from jobagent.llm.meter import Meter
    from jobagent.recorder import ats_family

    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    url_a, server_a = _serve(tmp_path / "a", TRANSFER_A)
    url_b, server_b = _serve(tmp_path / "b", TRANSFER_B)

    def scripted(contents: list[str]) -> LLMClient:
        sdk = MagicMock()
        sdk.chat.completions.create.side_effect = [
            MagicMock(
                usage=MagicMock(prompt_tokens=100, completion_tokens=50),
                choices=[MagicMock(message=MagicMock(content=c))],
            )
            for c in contents
        ]
        return LLMClient(meter=Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING), run_id="t", sdk=sdk)

    script = [
        json.dumps({"action": "fill_text", "field": "Full name", "value": "Jordan Example"}),
        json.dumps({"action": "check", "field": "Relocate?", "value": "Yes"}),
        json.dumps({"action": "click", "field": "Submit application"}),
    ]
    builder = PlaybookBuilder("placeholder-family")
    client = scripted(script)
    with BrowserSession(expected_domain="127.0.0.1", allow_submit=False) as session:
        agent = BaselineA(
            client=client,
            session=session,
            profile=load_profile(TEST_PROFILE_PATH),
            run_id="learn-transfer",
            builder=builder,
        )
        gate = agent.run(url_a)
    assert gate.ok, gate.failed_checks
    # finding 1: the builder family is snapshot-derived, not the bare host
    with BrowserSession(expected_domain="127.0.0.1") as session:
        session.goto(url_a)
        assert builder.ats_family == ats_family(url_a, session.snapshot())

    playbook = builder.build()
    relocate = next(s for s in playbook.steps if s.field == "Relocate?")
    # finding 2: the recorded value is the portable LABEL, not the raw DOM value "1"
    assert relocate.value == "Yes"
    # finding 4: ranked candidates are recorded alongside the executed strategy
    name_step = next(s for s in playbook.steps if s.field == "Full name")
    types = {s.type for s in name_step.strategies}
    assert "role+label" in types and "name" in types  # portable candidates
    assert any(s.successes >= 1 for s in name_step.strategies)  # winner keeps its counter

    store = PlaybookStore(root=tmp_path / "store")
    store.save(playbook)
    session = sessions(expected_domain="127.0.0.1")
    result = _executor(session, store, matcher=lambda q: None).run(url_b)
    # learned fields transfer: label→value resolves "Yes"→"true" on B, portable selectors hit
    assert result.ok, (result.failed, result.unfilled)
    assert session.page.locator('[name="relocate"][value="true"]').is_checked()
    assert session.page.input_value("#beta") == "Jordan Example"
    server_a.shutdown()
    server_b.shutdown()


# ── free text the templates can answer is never learned, asked, or saved ──


def test_templates_know_which_questions_they_own() -> None:
    templates = _templates()
    assert templates.matches("Why do you want to work here?")
    assert templates.matches("Cover letter")
    assert not templates.matches("Describe your greatest weakness")


def test_template_question_without_context_stays_unfilled_and_is_never_asked(
    sessions, form_url: str, store_with_playbook: tuple[PlaybookStore, str]
) -> None:
    store, _ = store_with_playbook
    asked: list[str] = []

    def ask(question: str) -> str:
        asked.append(question)
        return "an invented answer"

    session = sessions(expected_domain="127.0.0.1")
    executor = ReplayExecutor(
        session=session,
        store=store,
        templates=_templates(),
        profile=load_profile(TEST_PROFILE_PATH),
        context={"role": "", "company": ""},
        matcher=lambda question: "Blue" if "favorite color" in question.casefold() else None,
        ask_matcher=ask,
    )
    result = executor.run(form_url)
    assert "Why do you want to work here?" in result.unfilled
    assert asked == []  # a wrong company name must never be invented or saved


# ── Task 19: demographic-data consent on replay — profile setting, never AI, never saved ──

_CONSENT_FORM = """<!doctype html><html><body><form>
  <label for="n">Full name</label><input id="n" name="n">
  <label><input id="consent" name="consent" type="checkbox" aria-required="true">
    I consent to the collection of my voluntary demographic data</label>
  <button type="submit">Submit application</button>
</form></body></html>"""


def _resolver_replay(sessions, tmp_path: Path, form: str, mutate_profile, checked_selector: str | None = None):
    """Replay `form` through the real resolver with an ask that records and answers nothing."""
    from jobagent.matcher import QuestionMatcher, QuestionResolver, load_canonical

    (tmp_path / "index.html").write_text(form, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/index.html"
    try:
        profile = load_profile(TEST_PROFILE_PATH)
        mutate_profile(profile)
        with BrowserSession(expected_domain="127.0.0.1") as probe:
            probe.goto(url)
            family = ats_family(url, probe.snapshot())
        store = PlaybookStore(root=tmp_path / "store")
        store.save(PlaybookBuilder(family, profile_fingerprint(profile)).build())

        asked: list[str] = []

        def ask(question: str, feedback: str | None) -> str:
            asked.append(question)
            raise AssertionError("the AI must not be asked")

        resolver = QuestionResolver(
            matcher=QuestionMatcher(profile=profile, canonical=load_canonical()),
            store=store,
            profile=profile,
            ask=ask,
        )
        session = sessions(expected_domain="127.0.0.1")
        executor = ReplayExecutor(
            session=session,
            store=store,
            templates=FreeTextTemplates(profile["templates"]),
            profile=profile,
            matcher=resolver.answer,
            ask_matcher=resolver.answer,  # the production wiring: the ask pass uses the same resolver
        )
        result = executor.run(url)
        return result, session, asked, store.load_answers(profile_fingerprint(profile))
    finally:
        server.shutdown()


def _consent_replay(sessions, tmp_path: Path, consent: str | None):
    def mutate(profile: dict) -> None:
        profile["sensitive"].pop("consent_demographic_data", None)
        if consent is not None:
            profile["sensitive"]["consent_demographic_data"] = consent

    result, session, asked, saved = _resolver_replay(sessions, tmp_path, _CONSENT_FORM, mutate)
    return result, session.page.is_checked("#consent"), asked, saved


def test_replay_fills_consent_from_profile_without_ai_or_saving(sessions, tmp_path: Path) -> None:
    result, checked, asked, saved = _consent_replay(sessions, tmp_path, "Yes")
    assert checked
    assert asked == []
    assert saved == {}  # no consent answer is written to answers-*.json
    assert any(a.field.startswith("I consent") for a in result.actions)


def test_replay_missing_consent_setting_leaves_box_empty_and_run_not_ok(sessions, tmp_path: Path) -> None:
    result, checked, asked, saved = _consent_replay(sessions, tmp_path, None)
    assert not checked
    assert asked == []  # honest failure: no AI fallback for a sensitive field (V6)
    assert saved == {}
    assert not result.ok


# ── Task 20: current employer on replay — a profile fact, never the AI ──

_EMPLOYER_FORM = """<!doctype html><html><body><form>
  <label for="emp">Current Company</label><input id="emp" name="emp" aria-required="true">
  <button type="submit">Submit application</button>
</form></body></html>"""


def test_replay_fills_current_employer_from_profile_with_no_ai(sessions, tmp_path: Path) -> None:
    result, session, asked, saved = _resolver_replay(sessions, tmp_path, _EMPLOYER_FORM, lambda profile: None)
    assert result.ok, (result.failed, result.unfilled)
    assert session.page.input_value("#emp") == "Acme Corp"
    assert asked == [] and saved == {}


def test_replay_missing_current_employer_fails_honestly_with_no_ai_call(sessions, tmp_path: Path) -> None:
    result, session, asked, saved = _resolver_replay(
        sessions, tmp_path, _EMPLOYER_FORM, lambda profile: profile["facts"].pop("current_employer")
    )
    assert not result.ok
    assert any("Current Company" in entry for entry in result.unfilled)
    assert session.page.input_value("#emp") == ""
    assert asked == [] and saved == {}


def test_replay_runner_writes_a_manifest_row_with_the_measured_determinism(
    tmp_path: Path, form_url: str, monkeypatch
) -> None:
    import json as _json

    from jobagent.llm.meter import Meter
    from jobagent.replay import __main__ as replay_cli

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4")
    family, playbook = _recorded_playbook(form_url, resume)
    store_root = tmp_path / "store"
    PlaybookStore(root=store_root).save(playbook)
    PlaybookStore(root=store_root).save_answer(
        question="What is your favorite color?",
        raw='{"action": "fill_text", "field": "What is your favorite color?", "value": "Blue"}',
        fields=["What is your favorite color?"],
        profile_id=TEST_PROFILE_ID,
    )
    runs = tmp_path / "runs"
    monkeypatch.setattr(replay_cli, "Meter", lambda: Meter(path=runs / "tokens.jsonl", pricing={}))

    code = replay_cli.main(
        [form_url, "--store-root", str(store_root), "--no-ask", "--role", "Engineer", "--company", "Acme"]
        + ["--profile", str(_profile_beside(tmp_path))]
    )
    assert code == 0
    row = _json.loads((runs / "manifests.jsonl").read_text().strip())
    assert (row["agent"], row["leg"], row["ok"], row["determinism"]) == ("ours", "replay", True, "IDENTICAL")
    assert row["job"] == form_url and row["wall_seconds"] > 0


def test_replay_required_custom_dropdown_left_empty_is_reported_unfilled(sessions, tmp_path: Path) -> None:
    """Phase 5: replay reports a required combobox it did not fill; the run is not ok."""
    html = PAGE.replace(
        '<button type="submit">',
        '<label for="state">Which state do you reside in?</label>\n'
        '  <input id="state" role="combobox" aria-haspopup="list" aria-required="true" type="text">\n'
        '  <div style="display:none"><input id="iti" type="search" role="combobox" aria-required="true"></div>\n'
        '  <button type="submit">',
    )
    server, url = _served(tmp_path, html)
    try:
        resume = tmp_path / "resume.pdf"
        resume.write_bytes(b"%PDF-1.4 test")
        family, playbook = _recorded_playbook(url, resume)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(playbook)
        result = _executor(sessions(expected_domain="127.0.0.1"), store).run(url, family=family)
    finally:
        server.shutdown()
    assert not result.ok
    assert "Which state do you reside in?" in result.unfilled
    assert all("iti" not in key for key in result.unfilled)  # the hidden widget box is not a form field

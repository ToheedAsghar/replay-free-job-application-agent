"""Rung (c) healing tests — ONE metered repair call, V5-gated patch, V6 both sides.

Rule citations: docs/plan.md Task 12 (self-healing ladder rungs b/c, ordering vs
ask(), AC list), specs/validation.md V5 (storage-diff), V6 (sensitive questions
never reach the LLM), V8 (run limits bound the repair call like any AI call).
"""

from __future__ import annotations

import json
import logging
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from jobagent.browser.session import BrowserSession
from jobagent.config import TEST_PROFILE_PATH, load_profile, profile_fingerprint
from jobagent.healing import make_repair, repair_messages
from jobagent.healing.repair import parse_replacements
from jobagent.llm.meter import Meter
from jobagent.recorder import PlaybookBuilder, PlaybookStore, ats_family
from jobagent.replay import FreeTextTemplates, ReplayExecutor
from jobagent.validation.retry import RunGuard, RunLimitExceeded, RunLimits

TEST_PROFILE_ID = profile_fingerprint(load_profile(TEST_PROFILE_PATH))
TEST_PRICING = {"gpt-4o": {"input_per_1m": 2.5, "output_per_1m": 10.0}}

# Soft break: ids+names renamed, label text intact (Task 13's soft derivation).
SOFT_PAGE = """<!doctype html><html><body><form>
  <label for="full_name_v2">Full name</label>
  <input id="full_name_v2" name="full_name_v2" type="text" aria-required="true">
  <button type="submit">Submit application</button>
</form></body></html>"""

# Hard break: ids+labels renamed — the learned key "Full name" no longer exists.
HARD_PAGE = """<!doctype html><html><body><form>
  <label for="given">Given name</label>
  <input id="given" name="given_name" type="text" aria-required="true">
  <label for="nick">Nickname</label>
  <input id="nick" name="nick" type="text">
  <button type="submit">Submit application</button>
</form></body></html>"""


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


def _serve(tmp_path: Path, html: str) -> tuple[ThreadingHTTPServer, str]:
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/index.html"


def _family_of(session: BrowserSession, url: str) -> str:
    session.goto(url)
    return ats_family(url, session.snapshot())


def _templates() -> FreeTextTemplates:
    return FreeTextTemplates(load_profile(TEST_PROFILE_PATH)["templates"])


def _executor(session: BrowserSession, store: PlaybookStore, **kwargs) -> ReplayExecutor:
    context = {"role": "Software Engineer", "company": "Acme"}
    profile = load_profile(TEST_PROFILE_PATH)
    return ReplayExecutor(
        session=session, store=store, templates=_templates(), profile=profile, context=context, **kwargs
    )


def _learned_full_name_playbook(family: str) -> PlaybookBuilder:
    """The playbook a learn run recorded on the ORIGINAL page (old ids, old label)."""
    builder = PlaybookBuilder(family, TEST_PROFILE_ID)
    builder.record_success(
        field="Full name",
        action="fill_text",
        value="Jordan Example",
        selector='[id="full_name"]',
        selector_type="css",
        verified=True,
    )
    return builder


def _fake_sdk(reply: str) -> MagicMock:
    sdk = MagicMock()
    sdk.chat.completions.create.return_value = MagicMock(
        usage=MagicMock(prompt_tokens=120, completion_tokens=40),
        choices=[MagicMock(message=MagicMock(content=reply))],
    )
    return sdk


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ── unit: prompt (V6 both sides, no value payload), parsing, metering ──


def test_repair_prompt_omits_values_and_sensitive_targets() -> None:
    payload = {
        "snapshot": {
            "url": "http://127.0.0.1/apply",
            "fields": [
                {
                    "label": "Full name",
                    "name": "full_name",
                    "id": "full_name",
                    "tag": "input",
                    "type": "text",
                    "required": True,
                },
                {
                    "label": "How did you hear about us?",
                    "name": "hear",
                    "id": "hear",
                    "tag": "input",
                    "type": "text",
                    "required": True,
                },
                {
                    "label": "Years of experience",
                    "name": "yoe",
                    "id": "yoe",
                    "tag": "input",
                    "role": "combobox",
                    "type": "text",
                    "required": True,
                },
            ],
        },
        "steps": [
            {
                "field": "Full name",
                "action": "fill_text",
                "failure": "no recorded selector matched [id=full_name]",
                "value": "Jordan Example",
            },
            {
                "field": "How did you hear about us?",
                "action": "fill_text",
                "failure": "label drift",
                "value": "A friend",
            },
        ],
        # build_field_index never offers custom-dropdown keys, so the executor's
        # field list is dropdown-free by construction (edge-cases.md #1)
        "fields": ["Full name", "How did you hear about us?"],
    }
    content = repair_messages(payload)[0]["content"]
    # the non-sensitive step IS placed, with its failure reason
    assert "Full name" in content
    assert "no recorded selector matched" in content
    # V6: the sensitive question never reaches the prompt — step, field, and snapshot
    assert "How did you hear about us?" not in content
    assert "A friend" not in content
    # the custom dropdown is dropped from the snapshot the AI sees
    assert "Years of experience" not in content
    # no `value` payload anywhere: the AI maps locators, it never sees answers
    assert '"value"' not in content
    assert "Jordan Example" not in content


def test_parse_replacements_tolerates_fences_and_drops_junk() -> None:
    good = {"step_field": "Full name", "page_key": "Given name", "selector": "#given"}
    assert parse_replacements(json.dumps([good])) == [good]
    # fenced output tolerated — parsing is not an AI retry (V4 untouched)
    assert parse_replacements(f"```json\n{json.dumps([good])}\n```") == [good]
    # junk → [] — never a retry, never a crash
    assert parse_replacements("I cannot help with that.") == []
    assert parse_replacements(json.dumps({"step_field": "x"})) == []  # object, not array
    # item-level drops: non-dicts, blank keys, and only the three mapping keys kept
    raw = json.dumps(
        [
            good,
            "nope",
            {"step_field": "Full name", "page_key": "", "selector": "#x"},
            {"step_field": " Email ", "page_key": " Email ", "selector": " #e ", "value": "LEAK"},
        ]
    )
    assert parse_replacements(raw) == [
        good,
        {"step_field": "Email", "page_key": "Email", "selector": "#e"},
    ]


def test_make_repair_spends_exactly_one_metered_repair_call(tmp_path: Path) -> None:
    reply = json.dumps([{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}])
    sdk = _fake_sdk(reply)
    meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
    repair = make_repair(run_id="unit-1", meter=meter, sdk=sdk)
    payload = {
        "snapshot": {
            "fields": [
                {
                    "label": "Given name",
                    "name": "given_name",
                    "id": "given",
                    "tag": "input",
                    "type": "text",
                    "required": True,
                }
            ]
        },
        "steps": [{"field": "Full name", "action": "fill_text", "failure": "label drift"}],
        "fields": ["Given name"],
    }
    assert repair(payload) == [{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}]
    assert sdk.chat.completions.create.call_count == 1  # exactly one call per invocation
    rows = _rows(tmp_path / "tokens.jsonl")
    assert len(rows) == 1
    assert rows[0]["purpose"] == "repair"
    assert rows[0]["model"] == "gpt-4o"
    assert rows[0]["error"] is None
    # the metered prompt is the V6-filtered one
    sent = sdk.chat.completions.create.call_args.kwargs["messages"]
    assert "Given name" in sent[0]["content"]


# ── AC: soft break heals via rung (b) with 0 meter rows, heal logged ──


def test_soft_break_heals_via_rung_b_with_zero_meter_rows(sessions, tmp_path: Path, caplog) -> None:
    server, url = _serve(tmp_path, SOFT_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())

        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        repair_calls: list[dict] = []
        ask_calls: list[str] = []

        def repair(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return []

        def ask_spy(question: str) -> str:
            ask_calls.append(question)
            return "Blue"

        with caplog.at_level(logging.WARNING, logger="jobagent.replay.executor"):
            result = _executor(session, store, repair=repair, ask_matcher=ask_spy).run(url)

        assert result.ok, (result.failed, result.unfilled)
        assert session.page.input_value("#full_name_v2") == "Jordan Example"  # read-back truth
        # heal logged (no silent skips), and rung (b) spent nothing
        assert any("heal" in record.message and "Full name" in record.message for record in caplog.records)
        assert repair_calls == []  # locatable via rung (b) → no trigger for rung (c)
        assert ask_calls == []
        totals = meter.totals("soft-break")
        assert totals["calls"] == 0
        assert not (tmp_path / "tokens.jsonl").exists()
    finally:
        server.shutdown()


# ── AC: hard break → 1 repair row, 0 new-question rows, re-key, free re-runs ──


def test_hard_break_one_repair_row_rekeys_playbook_and_reruns_free(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())
        playbook_path = store.playbook_path(family)
        before = playbook_path.read_bytes()
        assert store.load(family).step_for("Full name") is not None

        reply = json.dumps([{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}])
        sdk = _fake_sdk(reply)
        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        repair = make_repair(run_id="hard-1", meter=meter, sdk=sdk)
        ask_calls: list[str] = []

        def ask_spy(question: str) -> str:
            ask_calls.append(question)
            return "Blue"

        result1 = _executor(session, store, repair=repair, ask_matcher=ask_spy).run(url)

        # exactly 1 repair row, 0 new-question rows (rung (c) ran before ask())
        assert sdk.chat.completions.create.call_count == 1
        rows = _rows(tmp_path / "tokens.jsonl")
        assert len(rows) == 1
        assert rows[0]["purpose"] == "repair"
        assert [row for row in rows if row["purpose"] == "new-question"] == []
        assert ask_calls == []  # the renamed learned field is never re-asked as 'new'

        # filled with the PLAYBOOK value, not any AI-authored content
        assert session.page.input_value("#given") == "Jordan Example"
        assert result1.ok, (result1.failed, result1.unfilled)

        # V5 storage-diff: re-keyed step + recorded selector (successes >= 1)
        after = playbook_path.read_bytes()
        assert after != before
        healed = store.load(family)
        assert healed.step_for("Full name") is None
        step = healed.step_for("Given name")
        assert step is not None
        assert step.value == "Jordan Example"
        assert any(strategy.selector == "#given" and strategy.successes >= 1 for strategy in step.strategies)

        # immediate re-run: 0 repair calls, same log — then two post-patch
        # re-runs produce IDENTICAL action logs (determinism)
        repair2_calls: list[dict] = []

        def repair2(payload: dict) -> list[dict]:
            repair2_calls.append(payload)
            return []

        result2 = _executor(session, store, repair=repair2, ask_matcher=ask_spy).run(url)
        result3 = _executor(session, store, repair=repair2, ask_matcher=ask_spy).run(url)
        assert repair2_calls == []  # 0 calls on both re-runs
        assert ask_calls == []
        assert result2 == result3  # IDENTICAL action logs
        assert result2 == result1  # the healed run replays byte-for-byte
        assert _rows(tmp_path / "tokens.jsonl") == rows  # no new meter rows either
    finally:
        server.shutdown()


# ── AC: a replacement failing the locator check is rejected, store untouched ──


def test_repair_locator_check_rejects_bad_selector_store_untouched(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()

        # each case is a repair replacement the V1-analog locator check must refuse:
        # empty, 0 matches, ≥2 matches (the page really has two inputs)
        for selector in ("", "#nope", "input"):
            if selector:
                expected = {"#nope": 0, "input": 2}[selector]
                assert session.page.locator(selector).count() == expected
            repair_calls: list[dict] = []

            def repair(payload: dict, selector: str = selector) -> list[dict]:
                repair_calls.append(payload)
                return [{"step_field": "Full name", "page_key": "Given name", "selector": selector}]

            result = _executor(session, store, repair=repair).run(url)
            assert len(repair_calls) == 1, f"exactly one repair call for {selector!r} — no generic retry"
            assert playbook_path.read_bytes() == pristine, f"V5: store untouched for {selector!r}"
            assert "Given name" in result.unfilled, f"field reported for {selector!r}"
            assert result.failed == ()
            assert session.page.input_value("#given") == "", f"never executed for {selector!r}"
    finally:
        server.shutdown()


# ── AC: sibling guard (unique anchor) + ambiguous-anchor own-uniqueness ──


def test_repair_sibling_guard_rejects_wrong_element(sessions, tmp_path: Path, caplog) -> None:
    page = """<!doctype html><html><body><form>
      <label for="given">Given name</label>
      <input id="given" name="given_name" type="text" aria-required="true">
      <label for="nick">Nickname</label>
      <input id="nick" name="nick" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()

        # the locator resolves to exactly one element — but NOT the matched entry's
        # element (unique anchor [id="given"]) → PR #19 invariant refuses it
        def repair(payload: dict) -> list[dict]:
            return [{"step_field": "Full name", "page_key": "Given name", "selector": "#nick"}]

        with caplog.at_level(logging.WARNING, logger="jobagent.replay.executor"):
            result = _executor(session, store, repair=repair).run(url)

        assert any("another element" in record.message for record in caplog.records)
        assert session.page.input_value("#nick") == ""  # sibling never touched
        assert session.page.input_value("#given") == ""  # target never touched either
        assert "Given name" in result.unfilled
        assert playbook_path.read_bytes() == pristine  # V5: rejected → store untouched
    finally:
        server.shutdown()


def test_repair_ambiguous_anchor_applies_own_uniqueness_only(sessions, tmp_path: Path) -> None:
    page = """<!doctype html><html><body><form>
      <input name="email" type="text" aria-required="true">
      <input name="email" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="email",
            action="fill_text",
            value="jordan@example.com",
            selector='[id="email_typo"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())

        # T1: matched step whose strategies AND rung (b) both miss — the entry
        # selector is ambiguous (duplicate names), no labels to re-locate by
        def repair(payload: dict) -> list[dict]:
            return [{"step_field": "email", "page_key": "email", "selector": 'input[name="email"]:first-of-type'}]

        result1 = _executor(session, store, repair=repair).run(url)
        # ambiguous anchor → own-uniqueness only (exactly one element), accepted
        inputs = session.page.locator('input[name="email"]')
        assert inputs.first.input_value() == "jordan@example.com"
        assert inputs.nth(1).input_value() == ""  # sibling untouched
        assert result1.ok, (result1.failed, result1.unfilled)

        # V5: the accepted locator is recorded for the next run
        healed = store.load(family)
        step = healed.step_for("email")
        assert step is not None
        assert any(
            strategy.selector == 'input[name="email"]:first-of-type' and strategy.successes >= 1
            for strategy in step.strategies
        )

        # re-run: the recorded strategy resolves → 0 repair calls, identical log
        repair2_calls: list[dict] = []

        def repair2(payload: dict) -> list[dict]:
            repair2_calls.append(payload)
            return []

        result2 = _executor(session, store, repair=repair2).run(url)
        assert repair2_calls == []
        assert result2 == result1
    finally:
        server.shutdown()


# ── AC: V6 — sensitive target rejected before execution, never persisted ──


def test_v6_repair_rejects_sensitive_target_and_filters_prompt(sessions, tmp_path: Path, caplog) -> None:
    page = """<!doctype html><html><body><form>
      <label for="given">Given name</label>
      <input id="given" name="given_name" type="text" aria-required="true">
      <label for="hear">How did you hear about us?</label>
      <input id="hear" name="hear" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()

        payloads: list[dict] = []

        # a hostile/mistaken replacement naming the sensitive field: rejected
        # before use, exactly as if it failed V1
        def repair(payload: dict) -> list[dict]:
            payloads.append(payload)
            return [{"step_field": "Full name", "page_key": "How did you hear about us?", "selector": "#hear"}]

        with caplog.at_level(logging.WARNING, logger="jobagent.replay.executor"):
            result = _executor(session, store, repair=repair).run(url)

        assert any("V6" in record.message for record in caplog.records)
        assert session.page.input_value("#hear") == ""  # never executed
        assert session.page.input_value("#given") == ""  # the replacement named the wrong target
        assert "Given name" in result.unfilled  # field reported
        assert playbook_path.read_bytes() == pristine  # never persisted (V5 storage-diff)

        # prompt side: the payload the AI would see carries neither the sensitive
        # field (step, snapshot, or offered keys) nor any `value`
        payload = payloads[0]
        assert "How did you hear about us?" not in payload["fields"]
        assert all(field.get("label") != "How did you hear about us?" for field in payload["snapshot"]["fields"])
        assert all("value" not in step for step in payload["steps"])
        content = repair_messages(payload)[0]["content"]
        assert "How did you hear about us?" not in content
        assert "Jordan Example" not in content
    finally:
        server.shutdown()


# ── ordering rule: repair first, ask only for fields with no candidate ──


def test_ask_runs_after_repair_and_never_reasks_repaired_field(sessions, tmp_path: Path) -> None:
    page = """<!doctype html><html><body><form>
      <label for="given">Given name</label>
      <input id="given" name="given_name" type="text" aria-required="true">
      <label for="fav">What is your favorite color?</label>
      <input id="fav" name="fav" type="text" aria-required="true">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())

        events: list[str] = []

        def repair(payload: dict) -> list[dict]:
            events.append("repair")
            return [{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}]

        def ask_spy(question: str) -> str:
            events.append("ask")
            assert question == "What is your favorite color?"  # never the renamed learned field
            return "Blue"

        result = _executor(session, store, repair=repair, ask_matcher=ask_spy).run(url)

        # ordering rule: the ONE repair call happens BEFORE ask()
        assert events == ["repair", "ask"]
        assert session.page.input_value("#given") == "Jordan Example"  # repaired from the playbook…
        assert session.page.input_value("#fav") == "Blue"  # …and only a genuinely new question is asked
        assert result.ok, (result.failed, result.unfilled)
    finally:
        server.shutdown()


# ── ask gate: kind-compatibility alone is superset noise, never a candidate ──

FAVORITE_PAGE = """<!doctype html><html><body><form>
  <label for="given">Given name</label>
  <input id="given" name="given_name" type="text" aria-required="true">
  <label for="fav">What is your favorite color?</label>
  <input id="fav" name="fav" type="text" aria-required="true">
  <button type="submit">Submit application</button>
</form></body></html>"""


def _superset_playbook(family: str) -> PlaybookBuilder:
    """Learned on the original page: the real field ('Full name') plus a superset
    step ('Company') that exists in the playbook but not on this form."""
    builder = PlaybookBuilder(family, TEST_PROFILE_ID)
    builder.record_success(
        field="Full name",
        action="fill_text",
        value="Jordan Example",
        selector='[id="full_name"]',
        selector_type="css",
        verified=True,
    )
    builder.record_success(
        field="Company",
        action="fill_text",
        value="Google",
        selector='[id="company"]',
        selector_type="css",
        verified=True,
    )
    return builder


def test_ask_not_blocked_by_superset_playbook_step(sessions, tmp_path: Path) -> None:
    """An off-form 'Company' step is no candidate for 'favorite color': the new
    question reaches ask(), while the renamed learned field ('Full name' →
    'Given name', similarity 0.615 ≥ threshold) stays gated and is never
    re-asked as 'new'."""
    server, url = _serve(tmp_path, FAVORITE_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_superset_playbook(family).build())

        def repair(payload: dict) -> list[dict]:
            return []  # repair declines both steps — Company stays unmatched

        ask_calls: list[str] = []

        def ask_spy(question: str) -> str:
            ask_calls.append(question)
            return "Blue"

        result = _executor(session, store, repair=repair, ask_matcher=ask_spy).run(url)

        assert ask_calls == ["What is your favorite color?"]  # only the genuinely new question
        assert session.page.input_value("#fav") == "Blue"
        assert "Given name" in result.unfilled  # learned field gated, never re-asked as 'new'
        assert session.page.input_value("#given") == ""
    finally:
        server.shutdown()


def test_t2_rejects_superset_step_mapping(sessions, tmp_path: Path) -> None:
    """T2 pairs on label drift, not bare kind: the superset 'Company' step is
    never offered, so its mapping onto 'Given name' is rejected and 'Google' is
    never written (V5: store untouched)."""
    server, url = _serve(tmp_path, FAVORITE_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_superset_playbook(family).build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()

        payloads: list[dict] = []

        def repair(payload: dict) -> list[dict]:
            payloads.append(payload)
            # the failure scenario: the AI maps the noise step onto the drift target
            return [{"step_field": "Company", "page_key": "Given name", "selector": "#given"}]

        result = _executor(session, store, repair=repair).run(url)

        assert len(payloads) == 1
        # only the label-drift step is offered; 'Company' is superset noise
        assert [step["field"] for step in payloads[0]["steps"]] == ["Full name"]
        assert session.page.input_value("#given") == ""  # 'Google' never written
        assert playbook_path.read_bytes() == pristine  # V5: rejected → store untouched
        assert "Given name" in result.unfilled
    finally:
        server.shutdown()


def test_t2_never_targets_t1_claimed_key(sessions, tmp_path: Path) -> None:
    """A key T1 already claimed (matched this run, no unique locator) is never
    offered as a T2 target: the superset step's mapping onto it is rejected."""
    page = """<!doctype html><html><body><form>
      <input name="full_name" type="text" aria-required="true">
      <input name="full_name" type="text">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="full_name",
            action="fill_text",
            value="Jordan Example",
            selector='[id="full_name_typo"]',
            selector_type="css",
            verified=True,
        )
        builder.record_success(
            field="Company",
            action="fill_text",
            value="Google",
            selector='[id="company"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()
        # T1 conditions: duplicate names (ambiguous anchor) + no label to re-locate by
        assert session.page.locator('[name="full_name"]').count() == 2

        payloads: list[dict] = []

        def repair(payload: dict) -> list[dict]:
            payloads.append(payload)
            # a unique selector would pass the locator check — the gate must be
            # the T1 claim itself, not locator luck
            return [
                {"step_field": "Company", "page_key": "full_name", "selector": 'input[name="full_name"]:first-of-type'}
            ]

        result = _executor(session, store, repair=repair).run(url)

        assert len(payloads) == 1
        assert [step["field"] for step in payloads[0]["steps"]] == ["full_name"]  # T1 only, no Company
        assert "full_name" not in payloads[0]["fields"]  # T1-claimed keys are not offered
        assert session.page.locator('[name="full_name"]').first.input_value() == ""  # 'Google' never written
        assert playbook_path.read_bytes() == pristine  # V5: rejected → store untouched
        assert "full_name" in result.unfilled
    finally:
        server.shutdown()


# ── spec boundary: radio groups pass on count() >= 1, never on the scalar rule ──


def test_repair_radio_group_passes_group_level_locator_check(sessions, tmp_path: Path) -> None:
    page = """<!doctype html><html><body><form>
      <fieldset>
        <legend>Move?</legend>
        <label><input type="radio" name="relocate" value="1" required> Yes</label>
        <label><input type="radio" name="relocate" value="0"> No</label>
      </fieldset>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Relocate?",
            action="check",
            value="Yes",  # portable label, not the raw DOM value
            selector='[name="relocate"]',
            selector_type="name",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        # legend renamed → the learned key is gone (T2 label drift); the group
        # selector matches 2 options — accepted on count() >= 1 for radios
        repair_calls: list[dict] = []

        def repair(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return [{"step_field": "Relocate?", "page_key": "Move?", "selector": '[name="relocate"]'}]

        result = _executor(session, store, repair=repair).run(url)

        assert len(repair_calls) == 1
        assert session.page.locator('[name="relocate"][value="1"]').is_checked()  # V2 read-back
        assert result.ok, (result.failed, result.unfilled)
        healed = store.load(family)
        assert healed.step_for("Relocate?") is None
        assert healed.step_for("Move?") is not None  # re-keyed
    finally:
        server.shutdown()


def test_repair_radio_executes_the_validated_selector(sessions, tmp_path: Path) -> None:
    """The locator the locator-check validates is the one radio repair exercises:
    the AI-supplied group is checked (V2 read-back verifies that same group),
    never the fresh-snapshot entry's different group."""
    page = """<!doctype html><html><body><form>
      <fieldset>
        <legend>Move?</legend>
        <label><input type="radio" name="relocate" value="1" required> Yes</label>
        <label><input type="radio" name="relocate" value="0"> No</label>
      </fieldset>
      <fieldset>
        <legend>Other move?</legend>
        <label><input type="radio" name="other" value="1"> Yes</label>
        <label><input type="radio" name="other" value="0"> No</label>
      </fieldset>
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Relocate?",
            action="check",
            value="Yes",
            selector='[name="relocate"]',
            selector_type="name",
            verified=True,
        )
        store = PlaybookStore(root=tmp_path / "store")
        store.save(builder.build())

        def repair(payload: dict) -> list[dict]:
            # both groups resolve (count >= 1) — the AI names the second group
            return [{"step_field": "Relocate?", "page_key": "Move?", "selector": '[name="other"]'}]

        result = _executor(session, store, repair=repair).run(url)

        assert session.page.locator('[name="other"][value="1"]').is_checked()  # the validated group
        assert not session.page.locator('[name="relocate"][value="1"]').is_checked()  # entry group untouched
        assert result.ok, (result.failed, result.unfilled)
        healed = store.load(family)
        step = healed.step_for("Move?")
        assert step is not None
        assert any(strategy.selector == '[name="other"]' for strategy in step.strategies)  # exercised locator persisted
    finally:
        server.shutdown()


# ── V8 boundary: the repair call runs under RunGuard like any AI call ──


def test_run_guard_budget_stops_before_repair_call(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())

        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        meter.record(
            run_id="guard-1",
            purpose="warmup",
            model="gpt-4o",
            prompt_tokens=500,
            completion_tokens=0,
            latency_ms=1.0,
        )
        guard = RunGuard(
            run_id="guard-1",
            meter=meter,
            limits=RunLimits(
                max_tokens_per_run=100,
                max_usd_per_run=1.0,
                max_actions_per_page=100,
                expected_domain="127.0.0.1",
            ),
        )
        repair_calls: list[dict] = []

        def repair(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return []

        with pytest.raises(RunLimitExceeded) as excinfo:
            _executor(session, store, repair=repair, guard=guard).run(url)
        assert excinfo.value.check == "token cap"
        assert repair_calls == []  # budget checked BEFORE the call — never spent
    finally:
        server.shutdown()


def _over_budget_guard(run_id: str, meter: Meter, *, max_actions: int = 100) -> RunGuard:
    meter.record(
        run_id=run_id,
        purpose="warmup",
        model="gpt-4o",
        prompt_tokens=500,
        completion_tokens=0,
        latency_ms=1.0,
    )
    return RunGuard(
        run_id=run_id,
        meter=meter,
        limits=RunLimits(
            max_tokens_per_run=100,
            max_usd_per_run=1.0,
            max_actions_per_page=max_actions,
            expected_domain="127.0.0.1",
        ),
    )


def test_run_guard_budget_stops_before_ask_call(sessions, tmp_path: Path) -> None:
    """V8: the ask path is a metered LLM entry point — the token/$ caps are
    checked immediately before it, so an over-budget run never spends the call."""
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        # an off-form step: kind-compatible with 'Given name' but label-dissimilar,
        # so it does not gate the field out of the ask pass
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Company",
            action="fill_text",
            value="Google",
            selector='[id="company"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())

        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        guard = _over_budget_guard("guard-ask", meter)
        ask_calls: list[str] = []

        def ask_spy(question: str) -> str:
            ask_calls.append(question)
            return "Blue"

        with pytest.raises(RunLimitExceeded) as excinfo:
            _executor(session, store, ask_matcher=ask_spy, guard=guard).run(url)
        assert excinfo.value.check == "token cap"
        assert ask_calls == []  # budget checked BEFORE the call — never spent
    finally:
        server.shutdown()


def test_run_guard_budget_stops_before_matcher_call(sessions, tmp_path: Path) -> None:
    """V8: the deterministic pass's matcher entry point is budget-checked too."""
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Company",
            action="fill_text",
            value="Google",
            selector='[id="company"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())

        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        guard = _over_budget_guard("guard-matcher", meter)
        matcher_calls: list[str] = []

        def matcher_spy(key: str) -> str | None:
            matcher_calls.append(key)
            return None

        with pytest.raises(RunLimitExceeded) as excinfo:
            _executor(session, store, matcher=matcher_spy, guard=guard).run(url)
        assert excinfo.value.check == "token cap"
        assert matcher_calls == []  # budget checked BEFORE the call — never spent
    finally:
        server.shutdown()


def test_run_guard_counts_every_fill_as_page_action(sessions, tmp_path: Path) -> None:
    """V8: max-actions-per-page counts EVERY executed fill (playbook paths
    included), not only repaired ones — the second fill stops the run."""
    page = """<!doctype html><html><body><form>
      <label for="full">Full name</label>
      <input id="full" name="full_name" type="text" aria-required="true">
      <label for="nick">Nickname</label>
      <input id="nick" name="nick" type="text" aria-required="true">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Full name",
            action="fill_text",
            value="Jordan Example",
            selector='[id="full"]',
            selector_type="css",
            verified=True,
        )
        builder.record_success(
            field="Nickname",
            action="fill_text",
            value="Jo",
            selector='[id="nick"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())

        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        guard = _over_budget_guard("guard-actions", meter, max_actions=1)

        with pytest.raises(RunLimitExceeded) as excinfo:
            _executor(session, store, guard=guard).run(url)
        assert excinfo.value.check == "max actions per page"
        # the first fill ran (count 1 ≤ 1), the second was stopped before executing
        assert session.page.input_value("#full") == "Jordan Example"
        assert session.page.input_value("#nick") == ""
    finally:
        server.shutdown()


def test_failed_playbook_field_is_not_a_repair_target(sessions, tmp_path: Path) -> None:
    """A playbook step whose execution failed V2 marks the key failed: it is no
    longer a T2 target, so an unmatched superset step cannot overwrite it."""
    page = """<!doctype html><html><body><form>
      <label for="email">Email</label>
      <input id="email" name="email" type="text" aria-required="true" oninput="this.value=''">
      <button type="submit">Submit application</button>
    </form></body></html>"""
    server, url = _serve(tmp_path, page)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        builder.record_success(
            field="Email",
            action="fill_text",
            value="jordan@example.com",
            selector='[id="email"]',
            selector_type="css",
            verified=True,
        )
        builder.record_success(
            field="Company",
            action="fill_text",
            value="Google",
            selector='[id="company"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()

        repair_calls: list[dict] = []

        def repair(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return [{"step_field": "Company", "page_key": "Email", "selector": "#email"}]

        result = _executor(session, store, repair=repair).run(url)

        # the V2-failed key leaves no eligible T2 target → rung (c) never triggers
        assert repair_calls == []
        assert any("Email" in entry for entry in result.failed)  # honest per-field report
        assert playbook_path.read_bytes() == pristine
        assert session.page.input_value("#email") == ""
    finally:
        server.shutdown()


# ── runner wiring: split resolvers (ask disabled first), repair + meter ──


def test_replay_runner_heals_hard_break_with_single_repair_row(tmp_path: Path, capsys, monkeypatch) -> None:
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        store_root = tmp_path / "store"
        # the playbook as learned on the original page, pinned to this family
        # (what Task 14's --family flag does; here we just save under it)
        session = BrowserSession(expected_domain="127.0.0.1")
        session.start()
        try:
            family = _family_of(session, url)
        finally:
            session.close()
        store = PlaybookStore(root=store_root)
        store.save(_learned_full_name_playbook(family).build())

        reply = json.dumps([{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}])
        sdk = _fake_sdk(reply)
        ask_calls: list[str] = []

        def fake_make_repair(*, run_id: str, meter: Meter, **_kwargs: object):
            return make_repair(run_id=run_id, meter=meter, sdk=sdk)

        def fakemake_ask(run_id: str, meter: Meter, profile: dict):
            def ask(question: str, feedback: str | None = None) -> str:
                ask_calls.append(question)
                return json.dumps({"action": "fill_text", "field": question, "value": "SPY"})

            return ask

        monkeypatch.setattr("jobagent.replay.__main__.make_repair", fake_make_repair)
        monkeypatch.setattr("jobagent.replay.__main__.make_ask", fakemake_ask)
        monkeypatch.setattr(
            "jobagent.replay.__main__.Meter",
            lambda: Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING),
        )

        from jobagent.replay.__main__ import main as replay_main

        code = replay_main(
            [url, "--store-root", str(store_root), "--role", "Engineer", "--company", "Acme"]
            + ["--profile", str(TEST_PROFILE_PATH)]
        )
        assert code == 0
        out = capsys.readouterr().out

        # exactly 1 repair row, 0 new-question rows — and the run stayed deterministic
        assert "LLM calls during replay: 1" in out
        assert "REPLAY DETERMINISM: IDENTICAL" in out
        assert f"ats_family: {family}" in out
        assert "Given name: fill_text='Jordan Example' [playbook]" in out
        rows = _rows(tmp_path / "tokens.jsonl")
        assert len(rows) == 1
        assert rows[0]["purpose"] == "repair"
        assert [row for row in rows if row["purpose"] == "new-question"] == []
        assert ask_calls == []  # the renamed learned field was never re-asked
        assert sdk.chat.completions.create.call_count == 1

        # V5: the runner persisted the re-key for the next run
        healed = PlaybookStore(root=store_root).load(family)
        assert healed is not None
        assert healed.step_for("Given name") is not None
        assert healed.step_for("Full name") is None
    finally:
        server.shutdown()


# ── action log order: a healed run and the run after its patch log the same actions ──


def test_healed_and_post_patch_runs_log_actions_in_the_same_order(sessions, tmp_path: Path) -> None:
    """The repaired step is first in playbook order, the directly matched step second.

    The healing run matches 'Nickname' directly and repairs 'Full name' (appended last
    when it runs), yet must report the log in playbook order; the run after the patch
    matches both directly and must report the same log.
    """
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = _learned_full_name_playbook(family)
        builder.record_success(
            field="Nickname",
            action="fill_text",
            value="JJ",
            selector='[id="nick"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())

        reply = json.dumps([{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}])
        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        healed = _executor(session, store, repair=make_repair(run_id="order", meter=meter, sdk=_fake_sdk(reply))).run(
            url
        )
        assert healed.ok, (healed.failed, healed.unfilled)
        assert [row["purpose"] for row in _rows(tmp_path / "tokens.jsonl")] == ["repair"]
        assert [action.field for action in healed.actions] == ["Given name", "Nickname"]  # playbook order

        repair_calls: list[dict] = []

        def no_repair(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return []

        post_patch = _executor(session, store, repair=no_repair).run(url)
        assert repair_calls == []  # the patched playbook matches directly — nothing to repair
        assert post_patch.ok, (post_patch.failed, post_patch.unfilled)
        assert post_patch.actions == healed.actions
    finally:
        server.shutdown()


# ── PR 1: duplicate-label uploads — honest failure, never a silent repair loop ──

# Hard-break shape: two optional file inputs share the label "Attach (v2)" (resume first).
DUPLICATE_UPLOAD_PAGE = """<!doctype html><html><body><form>
  <label class="visually-hidden" for="bp_8">Attach (v2)</label>
  <input id="bp_8" class="visually-hidden" type="file">
  <label class="visually-hidden" for="bp_9">Attach (v2)</label>
  <input id="bp_9" class="visually-hidden" type="file">
  <button type="submit">Submit application</button>
</form></body></html>"""

NO_FILE_PAGE = """<!doctype html><html><body><form>
  <label for="email">Email</label>
  <input id="email" name="email" type="text">
  <button type="submit">Submit application</button>
</form></body></html>"""


def _learned_resume_playbook(family: str, resume: Path) -> PlaybookBuilder:
    builder = PlaybookBuilder(family, TEST_PROFILE_ID)
    builder.record_success(
        field="Attach",
        action="upload_file",
        value=str(resume),
        selector='[id="resume_old"]',
        selector_type="css",
        verified=True,
    )
    return builder


def _resume(tmp_path: Path) -> Path:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test resume")
    return resume


def test_duplicate_label_upload_with_empty_repair_fails_run_and_keeps_store(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, DUPLICATE_UPLOAD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_resume_playbook(family, _resume(tmp_path)).build())
        playbook_path = store.playbook_path(family)
        pristine = playbook_path.read_bytes()

        repair_calls: list[dict] = []

        def repair(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return []

        result = _executor(session, store, repair=repair).run(url)

        assert len(repair_calls) == 1  # the learned upload is offered for repair exactly once
        assert repair_calls[0]["steps"][0]["field"] == "Attach"
        assert repair_calls[0]["steps"][0]["previous_selectors"] == ['[id="resume_old"]']
        assert not result.ok, "an unplaced learned upload with a spare file field must fail the run"
        assert any(message.startswith("Attach") for message in result.failed), result.failed
        assert playbook_path.read_bytes() == pristine  # V5: nothing patched
        assert session.page.locator("#bp_8").evaluate("el => el.files.length") == 0
    finally:
        server.shutdown()


def test_duplicate_label_upload_repaired_once_then_next_run_is_free(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, DUPLICATE_UPLOAD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_resume_playbook(family, _resume(tmp_path)).build())

        reply = json.dumps([{"step_field": "Attach", "page_key": "Attach (v2)", "selector": "#bp_8"}])
        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        repair = make_repair(run_id="upload-1", meter=meter, sdk=_fake_sdk(reply))

        result1 = _executor(session, store, repair=repair).run(url)
        assert result1.ok, (result1.failed, result1.unfilled)
        assert session.page.locator("#bp_8").evaluate("el => el.files.length") == 1
        assert store.load(family).step_for("Attach (v2)") is not None  # re-keyed and patched

        repair_calls: list[dict] = []

        def repair2(payload: dict) -> list[dict]:
            repair_calls.append(payload)
            return []

        result2 = _executor(session, store, repair=repair2).run(url)
        assert repair_calls == []  # the patched playbook matches directly
        assert result2.ok, (result2.failed, result2.unfilled)
        assert result2 == result1
        assert len(_rows(tmp_path / "tokens.jsonl")) == 1  # one repair row, ever
    finally:
        server.shutdown()


def test_unplaced_upload_without_spare_file_field_stays_ok(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, NO_FILE_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        builder = _learned_resume_playbook(family, _resume(tmp_path))
        builder.record_success(
            field="Email",
            action="fill_text",
            value="a@example.com",
            selector='[id="email"]',
            selector_type="css",
            verified=True,
        )
        store.save(builder.build())

        result = _executor(session, store, repair=lambda payload: []).run(url)

        assert result.ok, (result.failed, result.unfilled)
    finally:
        server.shutdown()


def test_repair_prompt_carries_previous_selectors_and_page_order_rule() -> None:
    payload = {
        "snapshot": {"fields": []},
        "steps": [
            {
                "field": "Attach",
                "action": "upload_file",
                "failure": "label drift: no page field matches this step's field",
                "previous_selectors": ['[id="resume_old"]'],
                "value": "/secret/resume.pdf",
            }
        ],
        "fields": ["Attach (v2)", "Attach (v2)#2"],
    }
    content = repair_messages(payload)[0]["content"]
    assert '"previous_selectors": ["[id=\\"resume_old\\"]"]' in content
    assert "/secret/resume.pdf" not in content
    assert "in page order" in content


# ── Task 21: a re-key keeps the old name, so one playbook replays both forms ──

ORIGINAL_PAGE = """<!doctype html><html><body><form>
  <label for="full_name">Full name</label>
  <input id="full_name" name="full_name" type="text" aria-required="true">
  <button type="submit">Submit application</button>
</form></body></html>"""


def test_rekey_keeps_both_names_and_both_forms_replay_from_one_playbook(sessions, tmp_path: Path) -> None:
    server, url = _serve(tmp_path, HARD_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        store = PlaybookStore(root=tmp_path / "store")
        store.save(_learned_full_name_playbook(family).build())
        reply = json.dumps([{"step_field": "Full name", "page_key": "Given name", "selector": "#given"}])
        sdk = _fake_sdk(reply)
        meter = Meter(path=tmp_path / "tokens.jsonl", pricing=TEST_PRICING)
        _executor(session, store, repair=make_repair(run_id="rk", meter=meter, sdk=sdk)).run(url)
        assert sdk.chat.completions.create.call_count == 1

        # both names are in the SAVED playbook (a reload proves it was persisted)
        healed = store.load(family)
        assert len(healed.steps) == 1
        assert healed.steps[0].field == "Given name"
        assert healed.steps[0].aliases == ["Full name"]
    finally:
        server.shutdown()

    # the original form (old label) now replays from the same playbook with 0 repair calls
    server2, original_url = _serve(tmp_path, ORIGINAL_PAGE)
    try:
        calls: list[dict] = []

        def repair_spy(payload: dict) -> list[dict]:
            calls.append(payload)
            return []

        # same family key, pinned: the two pages differ, the playbook is one
        result = _executor(session, store, repair=repair_spy).run(original_url, family=family)
        assert calls == []
        assert result.ok, (result.failed, result.unfilled)
        assert session.page.input_value("#full_name") == "Jordan Example"
        assert len(_rows(tmp_path / "tokens.jsonl")) == 1  # still only the one repair row
    finally:
        server2.shutdown()


def test_aliases_survive_save_load_and_builder_roundtrip(tmp_path: Path) -> None:
    builder = _learned_full_name_playbook("example.com:abc")
    playbook = builder.build()
    playbook.steps[0].aliases = ["Preferred Name"]
    store = PlaybookStore(root=tmp_path / "store")
    store.save(playbook)
    assert store.load("example.com:abc").steps[0].aliases == ["Preferred Name"]
    assert PlaybookBuilder.from_playbook(store.load("example.com:abc")).build().steps[0].aliases == ["Preferred Name"]
    # a playbook file written before aliases existed still loads
    path = store.playbook_path("example.com:abc")
    data = json.loads(path.read_text())
    del data["steps"][0]["aliases"]
    path.write_text(json.dumps(data))
    assert store.load("example.com:abc").steps[0].aliases == []


def test_alias_never_shadows_another_steps_live_field(sessions, tmp_path: Path) -> None:
    """Step X (re-keyed away from 'Full name') comes BEFORE step Y, which owns 'Full name' now."""
    server, url = _serve(tmp_path, ORIGINAL_PAGE)
    try:
        session = sessions(expected_domain="127.0.0.1")
        family = _family_of(session, url)
        builder = PlaybookBuilder(family, TEST_PROFILE_ID)
        for field, value, selector in (
            ("Given name", "Alice Wrong", '[id="given"]'),  # X: no such field on this page
            ("Full name", "Jordan Example", '[id="full_name"]'),  # Y: owns the page's field
        ):
            builder.record_success(
                field=field, action="fill_text", value=value, selector=selector, selector_type="css", verified=True
            )
        playbook = builder.build()
        playbook.steps[0].aliases = ["Full name"]  # X was once called "Full name"
        store = PlaybookStore(root=tmp_path / "store")
        store.save(playbook)

        result = _executor(session, store).run(url)

        assert session.page.input_value("#full_name") == "Jordan Example"  # Y's value, never X's
        assert [action.value for action in result.actions] == ["Jordan Example"]
    finally:
        server.shutdown()

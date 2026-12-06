"""Recorder tests — per-field playbook builder, ats_family fingerprint, V5 store gate.

Rule citations: specs/validation.md V5 (save-only-validated persistence).
"""

from __future__ import annotations

import json
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from jobagent.browser.session import BrowserSession
from jobagent.recorder import (
    Playbook,
    PlaybookBuilder,
    PlaybookStore,
    SelectorStrategy,
    Step,
    ats_family,
    ranked_strategies,
)
from jobagent.validation import ValidationError


def _record(builder: PlaybookBuilder, **kwargs) -> None:
    builder.record_success(verified=True, **kwargs)


def test_recorded_actions_become_ordered_per_field_steps() -> None:
    builder = PlaybookBuilder("greenhouse")
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    _record(
        builder, field="Full name", action="fill_text", value="Jordan", selector='[id="full_name"]', selector_type="css"
    )
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    playbook = builder.build()
    assert playbook.ats_family == "greenhouse"
    assert [step.field for step in playbook.steps] == ["Email", "Full name"]
    email = playbook.steps[0]
    assert email.action == "fill_text"
    assert email.value == "a@b.c"
    assert [(s.type, s.selector) for s in email.strategies] == [("name", '[name="email"]')]
    assert email.strategies[0].successes == 2


def test_selector_success_counters_promote_winner_to_rank_1() -> None:
    builder = PlaybookBuilder("greenhouse")
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[id="email"]', selector_type="css")
    for _ in range(3):
        _record(
            builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name"
        )
    step = builder.build().steps[0]
    assert [s.type for s in step.strategies] == ["name", "css"]
    assert step.strategies[0].successes == 3
    assert step.strategies[1].successes == 1


def test_ranked_strategies_follow_plan_order() -> None:
    # input fields: role+label → name → css → xpath (text is for clickable controls only)
    field = {"tag": "input", "id": "email", "name": "email", "label": "Email", "type": "text"}
    assert [s.type for s in ranked_strategies(field)] == ["role+label", "name", "css", "xpath"]
    # buttons get the text strategy
    button = {"tag": "button", "id": "save", "text": "Save draft"}
    assert [s.type for s in ranked_strategies(button)] == ["css", "xpath", "text"]


def test_ranked_strategies_escape_special_characters() -> None:
    strategies = {
        s.type: s.selector
        for s in ranked_strategies({"tag": "input", "id": 'weird"id', "name": 'na"me', "label": "Plain"})
    }
    assert strategies["name"] == '[name="na\\"me"]'
    assert strategies["css"] == '[id="weird\\"id"]'  # attribute form — dots/brackets/leading digits are fine
    # xpath flips the delimiter when the id contains a double quote
    assert strategies["xpath"] == "//*[@id='weird\"id']"
    label_strategies = {s.type: s.selector for s in ranked_strategies({"tag": "input", "label": 'La"bel'})}
    assert "'La\"bel'" in label_strategies["role+label"]


def test_ranked_strategies_resolve_in_dom(tmp_path: Path) -> None:
    """Every emitted strategy must actually resolve its control in a real DOM."""
    page = """<!doctype html><html><body><form>
      <label for="full_name">Full name</label>
      <input id="full_name" name="full_name" type="text">
      <input id="weird.id[0]" name="weird" type="text" aria-label="Weird field">
      <input id="after_label" name="after_label" type="checkbox">
      <label for="after_label">I agree</label>
      <button type="button">Save draft</button>
    </form></body></html>"""
    (tmp_path / "index.html").write_text(page, encoding="utf-8")
    handler = partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    session = BrowserSession(expected_domain="127.0.0.1")
    session.start()
    try:
        session.goto(f"http://127.0.0.1:{server.server_address[1]}/index.html")
        snapshot_fields = [
            {"tag": "input", "type": "text", "id": "full_name", "name": "full_name", "label": "Full name"},
            {"tag": "input", "type": "text", "id": "weird.id[0]", "name": "weird", "label": "Weird field"},
            {"tag": "button", "id": "", "text": "Save draft"},
            # label AFTER its control: the label-xpath must not grab a neighbour
            {"tag": "input", "type": "checkbox", "id": "after_label", "name": "after_label", "label": "I agree"},
        ]
        for field in snapshot_fields:
            strategies = ranked_strategies(field)
            assert strategies, field
            for strategy in strategies:
                assert session.page.locator(strategy.selector).count() >= 1, (
                    f"{strategy.type} selector {strategy.selector!r} resolved nothing for {field}"
                )
        # the label strategy resolves THE control, not the next one over
        for field, expected_id in (
            (
                {"tag": "input", "type": "text", "id": "full_name", "name": "full_name", "label": "Full name"},
                "full_name",
            ),
            (
                {"tag": "input", "type": "checkbox", "id": "after_label", "name": "after_label", "label": "I agree"},
                "after_label",
            ),
        ):
            label_strategy = next(s for s in ranked_strategies(field) if s.type == "role+label")
            assert session.page.locator(label_strategy.selector).first.get_attribute("id") == expected_id
    finally:
        session.close()
        server.shutdown()


def test_ats_family_fingerprint_routes_same_family_and_separates_others() -> None:
    assert ats_family("https://job-boards.greenhouse.io/reddit/jobs/1") == "greenhouse"
    assert ats_family("https://boards.greenhouse.io/acme/jobs/2") == "greenhouse"
    assert ats_family("https://jobs.lever.co/acme/123") == "lever"
    snapshot = {"fields": [{"tag": "input", "label": "Email", "name": "email"}]}
    first = ats_family("https://ats.example.com/apply", snapshot)
    assert first == ats_family("https://ats.example.com/apply", snapshot)
    assert first != ats_family("https://ats.example.com/apply", {"fields": [{"tag": "input", "label": "Phone"}]})
    assert first != ats_family("https://other.example.com/apply", snapshot)


def test_ats_family_handles_www_lookalikes_and_empty_host() -> None:
    assert ats_family("https://www.greenhouse.io/jobs") == "greenhouse"
    assert ats_family("https://notgreenhouse.io/jobs") != "greenhouse"  # lookalike host is NOT the family
    assert ats_family("file:///tmp/form.html") == "local"  # no hostname → non-empty label, never ""
    local = ats_family("file:///tmp/form.html", {"fields": [{"tag": "input", "label": "Email"}]})
    assert local.startswith("local:")


def test_fingerprint_signature_includes_type_and_legend() -> None:
    base = {"tag": "input", "type": "radio", "label": "Yes"}
    with_legend_q1 = {"fields": [{**base, "legend": "Authorized?"}]}
    with_legend_q2 = {"fields": [{**base, "legend": "Sponsorship?"}]}
    assert ats_family("https://x.example.com/f", with_legend_q1) != ats_family(
        "https://x.example.com/f", with_legend_q2
    )


def test_playbook_step_lookup_helpers() -> None:
    builder = PlaybookBuilder("greenhouse")
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    playbook = builder.build()
    step = playbook.step_for("Email")
    assert step is not None and step.value == "a@b.c"
    assert playbook.strategies_for("Email")[0].type == "name"
    assert playbook.step_for("Nope") is None
    assert playbook.strategies_for("Nope") == []


def test_from_playbook_accumulates_counters_across_runs() -> None:
    run1 = PlaybookBuilder("greenhouse")
    _record(run1, field="Email", action="fill_text", value="a@b.c", selector='[id="email"]', selector_type="css")
    first = run1.build()

    run2 = PlaybookBuilder.from_playbook(first)
    _record(run2, field="Email", action="fill_text", value="a@b.c", selector='[id="email"]', selector_type="css")
    _record(run2, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    second = run2.build()

    css = next(s for s in second.strategies_for("Email") if s.type == "css")
    name = next(s for s in second.strategies_for("Email") if s.type == "name")
    assert css.successes == 2  # run 1 + run 2, not overwritten
    assert name.successes == 1
    assert second.strategies_for("Email")[0].type == "css"  # promoted after tie... css=2 > name=1
    # the source playbook is untouched
    assert first.strategies_for("Email")[0].successes == 1


def test_build_is_immutable_against_later_records() -> None:
    builder = PlaybookBuilder("greenhouse")
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    playbook = builder.build()
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    # the previously returned playbook did not mutate behind our back
    assert playbook.strategies_for("Email")[0].successes == 1
    assert builder.build().strategies_for("Email")[0].successes == 2


def test_playbook_round_trip_serialize_reload_identical(tmp_path) -> None:
    builder = PlaybookBuilder("greenhouse")
    _record(builder, field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name")
    _record(
        builder,
        field="Resume",
        action="upload_file",
        value="/tmp/resume.pdf",
        selector='[id="resume"]',
        selector_type="css",
    )
    original = builder.build()
    store = PlaybookStore(root=tmp_path)
    path = store.save(original)
    assert path.exists()
    assert store.load("greenhouse") == original
    assert store.load("lever") is None


def test_store_rejects_path_like_family_names(tmp_path) -> None:
    store = PlaybookStore(root=tmp_path)
    for bad in ("", "..", "../evil", "a/b", "a\\b", ".hidden"):
        with pytest.raises(ValueError, match="ats_family"):
            store.save(Playbook(ats_family=bad, steps=[]))
        with pytest.raises(ValueError, match="ats_family"):
            store.load(bad)
    assert list(tmp_path.iterdir()) == []  # nothing written, nothing read


def test_v5_failed_v1_answer_never_reaches_store(tmp_path) -> None:
    """specs/validation.md V5 — storage diff: a failed V1 answer never touches the store."""
    store = PlaybookStore(root=tmp_path)
    with pytest.raises(ValidationError) as excinfo:
        store.save_answer(
            question="Why this role?",
            raw=json.dumps({"action": "fill_text", "field": "Nonexistent", "value": "guess"}),
            fields=["Why this role?"],
        )
    assert excinfo.value.rule == "V1"
    assert list(tmp_path.iterdir()) == []

    # a V1-passing answer persists and round-trips
    store.save_answer(
        question="Why this role?",
        raw=json.dumps({"action": "fill_text", "field": "Why this role?", "value": "Because."}),
        fields=["Why this role?"],
    )
    assert store.load_answers() == {"Why this role?": "Because."}

    # a later failed write leaves answers.json byte-for-byte unchanged
    answers_path = tmp_path / "memory" / "answers.json"
    before = answers_path.read_bytes()
    with pytest.raises(ValidationError):
        store.save_answer(
            question="Other?",
            raw=json.dumps({"action": "fill_text", "field": "Missing", "value": "x"}),
            fields=["Other?"],
        )
    assert answers_path.read_bytes() == before


def test_v5_save_answer_rejects_valueless_actions(tmp_path) -> None:
    """V1 passes a bare click; V5 must refuse to persist an empty answer."""
    store = PlaybookStore(root=tmp_path)
    with pytest.raises(ValidationError) as excinfo:
        store.save_answer(
            question="Why this role?",
            raw=json.dumps({"action": "click", "field": "Why this role?"}),
            fields=["Why this role?"],
        )
    assert excinfo.value.rule == "V5"
    assert list(tmp_path.iterdir()) == []


def test_v5_unverified_record_is_refused() -> None:
    builder = PlaybookBuilder("greenhouse")
    with pytest.raises(ValidationError) as excinfo:
        builder.record_success(
            field="Email",
            action="fill_text",
            value="a@b.c",
            selector='[name="email"]',
            selector_type="name",
            verified=False,
        )
    assert excinfo.value.rule == "V5"
    assert builder.build().steps == []


def test_v5_store_refuses_unvalidated_steps(tmp_path) -> None:
    store = PlaybookStore(root=tmp_path)
    unvalidated = Playbook(
        ats_family="greenhouse",
        steps=[
            Step(field="Email", action="fill_text", value="x", strategies=[SelectorStrategy("name", "[name=email]")])
        ],
    )
    with pytest.raises(ValidationError) as excinfo:
        store.save(unvalidated)
    assert excinfo.value.rule == "V5"
    assert list(tmp_path.iterdir()) == []


def test_absorb_preserves_zero_success_candidates(tmp_path) -> None:
    """A brand-new field absorbed from another playbook keeps its fallback ladder."""
    source = PlaybookBuilder("greenhouse")
    source.record_success(
        field="Email",
        action="fill_text",
        value="a@b.c",
        selector='[id="email"]',
        selector_type="css",
        verified=True,
        candidates=[SelectorStrategy("role+label", '[aria-label="Email"]'), SelectorStrategy("name", '[name="email"]')],
    )
    merged = PlaybookBuilder("greenhouse")
    merged.record_success(
        field="City",
        action="fill_text",
        value="Springfield",
        selector='[id="city"]',
        selector_type="css",
        verified=True,
    )
    merged.absorb(source.build())
    email = merged.build().step_for("Email")
    assert email is not None
    assert {s.type for s in email.strategies} == {"css", "role+label", "name"}
    assert [s.type for s in email.strategies if s.successes >= 1] == ["css"]


def test_playbook_file_name_has_no_colon_and_round_trips(tmp_path: Path) -> None:
    """host:hash families are saved as host_hash.json (a colon breaks Windows checkouts) and still load by family."""
    store = PlaybookStore(root=tmp_path)
    saved = store.save(Playbook(ats_family="127.0.0.1:7efcba018988", steps=[]))
    assert ":" not in saved.name
    assert saved.name == "127.0.0.1_7efcba018988.json"
    assert store.load("127.0.0.1:7efcba018988").ats_family == "127.0.0.1:7efcba018988"

"""Recorder tests — per-field playbook builder, ats_family fingerprint, V5 store gate.

Rule citations: specs/validation.md V5 (save-only-validated persistence).
"""

from __future__ import annotations

import json

import pytest

from jobagent.recorder import PlaybookBuilder, PlaybookStore, ats_family, ranked_strategies
from jobagent.validation import ValidationError


def test_recorded_actions_become_ordered_per_field_steps() -> None:
    builder = PlaybookBuilder("greenhouse")
    builder.record_success(
        field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name"
    )
    builder.record_success(
        field="Full name", action="fill_text", value="Jordan", selector="#full_name", selector_type="css"
    )
    builder.record_success(
        field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name"
    )
    playbook = builder.build()
    assert playbook.ats_family == "greenhouse"
    # per-field entries in first-record order, each with action + intended value + strategies
    assert [step.field for step in playbook.steps] == ["Email", "Full name"]
    email = playbook.steps[0]
    assert email.action == "fill_text"
    assert email.value == "a@b.c"
    assert [(s.type, s.selector) for s in email.strategies] == [("name", '[name="email"]')]
    assert email.strategies[0].successes == 2


def test_selector_success_counters_promote_winner_to_rank_1() -> None:
    builder = PlaybookBuilder("greenhouse")
    builder.record_success(field="Email", action="fill_text", value="a@b.c", selector="#email", selector_type="css")
    for _ in range(3):
        builder.record_success(
            field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name"
        )
    step = builder.build().steps[0]
    # most successes first — the winning selector is promoted to rank 1 (feeds research Q5)
    assert [s.type for s in step.strategies] == ["name", "css"]
    assert step.strategies[0].successes == 3
    assert step.strategies[1].successes == 1


def test_ranked_strategies_follow_plan_order() -> None:
    strategies = ranked_strategies({"tag": "input", "id": "email", "name": "email", "label": "Email", "type": "text"})
    assert [s.type for s in strategies] == ["role+label", "name", "css", "xpath", "text"]


def test_ats_family_fingerprint_routes_same_family_and_separates_others() -> None:
    # known families by URL
    assert ats_family("https://job-boards.greenhouse.io/reddit/jobs/1") == "greenhouse"
    assert ats_family("https://boards.greenhouse.io/acme/jobs/2") == "greenhouse"
    assert ats_family("https://jobs.lever.co/acme/123") == "lever"
    # unknown host: stable for the same DOM signature, distinct when the form or host changes
    snapshot = {"fields": [{"tag": "input", "label": "Email", "name": "email"}]}
    first = ats_family("https://ats.example.com/apply", snapshot)
    assert first == ats_family("https://ats.example.com/apply", snapshot)
    assert first != ats_family("https://ats.example.com/apply", {"fields": [{"tag": "input", "label": "Phone"}]})
    assert first != ats_family("https://other.example.com/apply", snapshot)


def test_playbook_round_trip_serialize_reload_identical(tmp_path) -> None:
    builder = PlaybookBuilder("greenhouse")
    builder.record_success(
        field="Email", action="fill_text", value="a@b.c", selector='[name="email"]', selector_type="name"
    )
    builder.record_success(
        field="Resume", action="upload_file", value="/tmp/resume.pdf", selector="#resume", selector_type="css"
    )
    original = builder.build()
    store = PlaybookStore(root=tmp_path)
    path = store.save(original)
    assert path.exists()
    assert store.load("greenhouse") == original
    assert store.load("lever") is None  # unknown family → no playbook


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
    assert list(tmp_path.iterdir()) == []  # storage diff: nothing written

    # a V1-passing answer does persist, and round-trips
    store.save_answer(
        question="Why this role?",
        raw=json.dumps({"action": "fill_text", "field": "Why this role?", "value": "Because."}),
        fields=["Why this role?"],
    )
    assert store.load_answers() == {"Why this role?": "Because."}

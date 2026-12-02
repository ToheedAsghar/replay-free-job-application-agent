"""Matcher tests — scoring, synonyms, V7 guards/opposite pairs, resolver paths.

Rule citations: specs/validation.md V6 (sensitive: zero LLM) and V7 (0.82 threshold
tuned here, guard keywords, opposite pairs). Fixture: jobagent/matcher/canonical.json
— real Greenhouse `?questions=true` texts, committed so tests run offline.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from jobagent.config import load_profile
from jobagent.matcher import (
    QuestionMatcher,
    QuestionResolver,
    forbidden_options_for,
    load_canonical,
    map_value_to_option,
    normalize,
    similarity,
)
from jobagent.recorder import PlaybookStore
from jobagent.validation import ValidationError

CANONICAL_PATH = Path(__file__).resolve().parent.parent / "jobagent" / "matcher" / "canonical.json"


def _matcher(profile: dict | None = None, canonical: list | None = None) -> QuestionMatcher:
    return QuestionMatcher(
        profile=profile or load_profile(), canonical=canonical if canonical is not None else load_canonical()
    )


def _resolver(**kwargs) -> QuestionResolver:
    profile = kwargs.pop("profile", None) or load_profile()
    store = kwargs.pop("store", None) or PlaybookStore(root=Path(kwargs.pop("root", "/tmp/unused-matcher-store")))
    return QuestionResolver(
        matcher=kwargs.pop("matcher", None) or _matcher(profile),
        store=store,
        profile=profile,
        **kwargs,
    )


# ── fixture + normalization/scoring ──


def test_canonical_fixture_is_real_greenhouse_text() -> None:
    data = json.loads(CANONICAL_PATH.read_text(encoding="utf-8"))
    assert "greenhouse.io" in data["provenance"] and "?questions=true" in data["provenance"]
    questions = data["questions"]
    assert len(questions) >= 15  # the ~15-entry bank from the plan
    for entry in questions:
        assert entry["text"] and entry["target"].split(":")[0] in {"fact", "sensitive", "template"}
    # spot-check texts captured from the live Reddit form
    texts = {entry["text"] for entry in questions}
    assert "Are you currently authorized to work in the U.S.?" in texts
    assert "How did you hear about this job?" in texts


def test_synonyms_bridge_us_and_right_to_work() -> None:
    # V7/plan seeds: US ↔ United States, "right to work" ↔ "authorized to work"
    score = similarity(
        "Do you have the right to work in the US?",
        "are you authorized to work in the united states",
    )
    assert score >= 0.82, score  # the threshold this suite tunes


def test_unrelated_question_scores_below_threshold() -> None:
    for wording in ("will you require visa sponsorship", "are you willing to relocate"):
        assert similarity("What is your favorite color?", wording) < 0.82
    assert _matcher().match("What is your favorite color?") is None


def test_normalize_casefolds_and_strips_punctuation() -> None:
    assert normalize("  Are you LEGALLY-authorized? ") == normalize("are you legally authorized")


# ── matching: facts, saved answers, guards ──


def test_fact_question_maps_via_accepted_wordings() -> None:
    result = _matcher().match("Do you have the right to work in the US?")
    assert result is not None
    assert result.target == "fact:work_authorization"
    assert result.score >= 0.82


def test_saved_answer_matches_by_paraphrase_without_ai() -> None:
    store = PlaybookStore(root=Path("/tmp/unused-saved-match"))
    store.save_answer(
        question="What is your favorite color?",
        raw='{"action": "fill_text", "field": "What is your favorite color?", "value": "Blue"}',
        fields=["What is your favorite color?"],
    )
    ask = MagicMock()
    resolver = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(), ask=ask)
    answer = resolver.answer("What is your favourite color?")  # paraphrase (British spelling)
    assert answer == "Blue"
    ask.assert_not_called()


def test_guard_rejects_cross_pair_question() -> None:
    # V7: a question carrying sponsorship guards must never resolve to work-authorization
    question = "Are you authorized to work in the United States and require sponsorship?"
    result = _matcher().match(question)
    assert result is None or result.target != "fact:work_authorization"


# ── resolver: sensitive (V6), new question (V1+V5), re-run at 0 calls ──


def test_resolver_sensitive_zero_llm() -> None:
    ask = MagicMock()
    resolver = _resolver(ask=ask)
    answer = resolver.answer("What gender identity do you most closely identify with?")
    assert answer == load_profile()["sensitive"]["gender"]
    ask.assert_not_called()  # V6: zero metered calls for sensitive categories


def test_resolver_new_question_one_metered_call_then_zero_on_rerun(tmp_path: Path) -> None:
    store = PlaybookStore(root=tmp_path)
    question = "Describe your greatest failure"
    raw = json.dumps({"action": "fill_text", "field": question, "value": "A story of growth."})

    ask1 = MagicMock(return_value=raw)
    first = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(), ask=ask1)
    assert first.answer(question) == "A story of growth."
    ask1.assert_called_once()

    # immediate re-run: the saved answer matches — zero further calls
    ask2 = MagicMock()
    second = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(), ask=ask2)
    assert second.answer(question) == "A story of growth."
    ask2.assert_not_called()
    assert store.load_answers() == {question: "A story of growth."}


def test_resolver_invalid_ai_answer_never_saved(tmp_path: Path) -> None:
    store = PlaybookStore(root=tmp_path)
    ask = MagicMock(return_value=json.dumps({"action": "fill_text", "field": "Wrong field", "value": "x"}))
    resolver = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(), ask=ask)
    with pytest.raises(ValidationError) as excinfo:
        resolver.answer("Describe your greatest failure")
    assert excinfo.value.rule == "V1"
    assert store.load_answers() == {}  # V5: storage diff — nothing written


def test_resolver_without_ask_returns_none_for_new_question(tmp_path: Path) -> None:
    resolver = _resolver(store=PlaybookStore(root=tmp_path))
    assert resolver.answer("Describe your greatest failure") is None


# ── value → option mapping (V7 opposite pairs) ──


def test_map_value_to_option_picks_by_meaning() -> None:
    assert map_value_to_option("Yes", ["No, I will require sponsorship", "Yes"]) == "Yes"
    assert (
        map_value_to_option(
            "I am not a protected veteran",
            ["I am a protected veteran", "I am not a protected veteran"],
        )
        == "I am not a protected veteran"
    )
    # short value contained in a longer option is a meaning match
    assert (
        map_value_to_option("No", ["No, I will not require sponsorship", "Yes"]) == "No, I will not require sponsorship"
    )


def test_map_value_to_option_negation_conflict_excludes_twin() -> None:
    # the affirmative twin scores high on similarity but is the OPPOSITE side
    picked = map_value_to_option(
        "I am not a veteran",
        ["I am a veteran", "I am not a protected veteran"],
    )
    assert picked == "I am not a protected veteran"


def test_map_value_to_option_forbidden_guard_changes_outcome() -> None:
    options = ["Yes with sponsorship required", "Affirmative"]
    # without the guard the sponsorship option wins (value tokens are a subset)
    assert map_value_to_option("Yes", options) == "Yes with sponsorship required"
    # with V7's forbidden words it can never be selected
    assert map_value_to_option("Yes", options, forbidden=("sponsorship", "visa")) is None


def test_forbidden_options_follow_the_question_guards() -> None:
    # V7 example: a "yes" for the authorized-to-work question can never pick a sponsorship option
    assert forbidden_options_for("Are you currently authorized to work in the U.S.?") == ("sponsorship", "visa")
    # the sponsorship question itself has nothing to forbid — its options ARE about sponsorship
    assert forbidden_options_for("Will you require visa sponsorship?") == ()

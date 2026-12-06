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

from jobagent.config import TEST_PROFILE_PATH, load_profile, profile_fingerprint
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

TEST_PROFILE_ID = profile_fingerprint(load_profile(TEST_PROFILE_PATH))


def _matcher(profile: dict | None = None, canonical: list | None = None) -> QuestionMatcher:
    return QuestionMatcher(
        profile=profile or load_profile(TEST_PROFILE_PATH),
        canonical=canonical if canonical is not None else load_canonical(),
    )


def _resolver(**kwargs) -> QuestionResolver:
    profile = kwargs.pop("profile", None) or load_profile(TEST_PROFILE_PATH)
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
        profile_id=TEST_PROFILE_ID,
    )
    ask = MagicMock()
    resolver = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(TEST_PROFILE_PATH), ask=ask)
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
    assert answer == load_profile(TEST_PROFILE_PATH)["sensitive"]["gender"]
    ask.assert_not_called()  # V6: zero metered calls for sensitive categories


def test_resolver_new_question_one_metered_call_then_zero_on_rerun(tmp_path: Path) -> None:
    store = PlaybookStore(root=tmp_path)
    question = "Describe your greatest failure"
    raw = json.dumps({"action": "fill_text", "field": question, "value": "A story of growth."})

    ask1 = MagicMock(return_value=raw)
    first = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(TEST_PROFILE_PATH), ask=ask1)
    assert first.answer(question) == "A story of growth."
    ask1.assert_called_once()

    # immediate re-run: the saved answer matches — zero further calls
    ask2 = MagicMock()
    second = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(TEST_PROFILE_PATH), ask=ask2)
    assert second.answer(question) == "A story of growth."
    ask2.assert_not_called()
    assert store.load_answers(TEST_PROFILE_ID) == {question: "A story of growth."}


def test_resolver_invalid_ai_answer_never_saved(tmp_path: Path) -> None:
    store = PlaybookStore(root=tmp_path)
    ask = MagicMock(return_value=json.dumps({"action": "fill_text", "field": "Wrong field", "value": "x"}))
    resolver = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(TEST_PROFILE_PATH), ask=ask)
    with pytest.raises(ValidationError) as excinfo:
        resolver.answer("Describe your greatest failure")
    assert excinfo.value.rule == "V1"
    assert store.load_answers(TEST_PROFILE_ID) == {}  # V5: storage diff — nothing written


def test_resolver_v4_retries_once_with_feedback_then_succeeds(tmp_path: Path) -> None:
    """V4: a V1 failure feeds one retry carrying the concrete error; success persists (V5)."""
    store = PlaybookStore(root=tmp_path)
    question = "Describe your greatest failure"
    fenced = "```json\n" + json.dumps({"action": "fill_text", "field": question, "value": "A story."}) + "\n```"
    valid = json.dumps({"action": "fill_text", "field": question, "value": "A story."})

    ask = MagicMock(side_effect=[fenced, valid])
    resolver = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(TEST_PROFILE_PATH), ask=ask)
    assert resolver.answer(question) == "A story."
    assert ask.call_count == 2  # exactly one retry, never more (V4)
    feedback = ask.call_args_list[1].args[1]  # second call carries the error feedback
    assert feedback is not None and "V1" in feedback
    assert store.load_answers(TEST_PROFILE_ID) == {question: "A story."}


def test_resolver_v4_one_retry_then_field_fail(tmp_path: Path) -> None:
    """V4 exhausts after one retry: field-fail (original rule preserved), storage untouched."""
    store = PlaybookStore(root=tmp_path)
    ask = MagicMock(return_value="not JSON at all")
    resolver = QuestionResolver(matcher=_matcher(), store=store, profile=load_profile(TEST_PROFILE_PATH), ask=ask)
    with pytest.raises(ValidationError) as excinfo:
        resolver.answer("Describe your greatest failure")
    assert excinfo.value.rule == "V1"
    assert ask.call_count == 2  # one attempt + exactly one retry
    assert store.load_answers(TEST_PROFILE_ID) == {}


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


# ── review round: V6 no-fallback, subset inflation, negation, guard parity ──

from jobagent.baseline.agent_a import _sensitive_key  # noqa: E402
from jobagent.matcher.normalize import negated  # noqa: E402


def _profile_without(key: str) -> dict:
    profile = load_profile(TEST_PROFILE_PATH)
    return {**profile, "sensitive": {k: v for k, v in profile["sensitive"].items() if k != key}}


def test_sensitive_marker_missing_profile_value_never_asks() -> None:
    """V6: a sensitive question with no profile value must fail — never fall to ask()."""
    ask = MagicMock()
    resolver = _resolver(profile=_profile_without("gender"), ask=ask)
    assert resolver.answer("What gender identity do you most closely identify with?") is None
    ask.assert_not_called()


def test_sensitive_target_missing_profile_value_never_asks() -> None:
    """V6 via matcher target: sensitive:* can never fall through to the AI either."""
    ask = MagicMock()
    canonical = [{"text": "Please share your heritage", "target": "sensitive:race"}]
    resolver = _resolver(
        profile=_profile_without("race"),
        matcher=_matcher(_profile_without("race"), canonical=canonical),
        ask=ask,
    )
    assert resolver.answer("Please share your heritage") is None
    ask.assert_not_called()


def test_sensitive_ethnicities_plural_is_detected() -> None:
    assert _sensitive_key("Please select up to 2 ethnicities that you most closely identify with.") == "race"


def test_negated_question_does_not_match_positive_wording() -> None:
    assert _matcher().match("Are you NOT willing to relocate?") is None


def test_single_token_subset_does_not_inflate_scores() -> None:
    # bare "relocate" in accepted_wordings must not swallow every question containing it
    assert _matcher().match("When can you relocate?") is None
    assert _matcher().match("Why are you unable to relocate?") is None


def test_saved_match_respects_cross_pair_guards() -> None:
    saved = {"Are you authorized to work in the U.S.?": "Yes"}
    result = _matcher().match("Are you authorized to work in the United States and require sponsorship?", saved=saved)
    assert result is None or result.target != "saved"  # V7 guard must not be bypassed via saved


def test_negation_handles_contractions() -> None:
    assert negated("I don't wish to answer") is True
    assert negated("It will not happen") is True
    # same-side contractions are compatible; opposite sides conflict
    assert map_value_to_option("I don't want it", ["I do not want it", "Yes"]) == "I do not want it"


def test_ask_messages_include_public_profile_but_never_sensitive() -> None:
    from jobagent.replay.runner import _ask_messages

    messages = _ask_messages("What is your LinkedIn?", load_profile(TEST_PROFILE_PATH))
    content = messages[0]["content"]
    assert '"facts"' in content and "work_authorization" in content  # facts are the answer source
    assert "sensitive" not in content and "Prefer not to say" not in content  # V6


# ── Task 20: "current company" is a profile fact; with no value it fails honestly, no AI call ──

EMPLOYER_QUESTIONS = [
    "Current Company",
    "What is your current employer?",
    "Current or most recent employer",
    "Most recent company",
]


@pytest.mark.parametrize("question", EMPLOYER_QUESTIONS)
def test_current_employer_resolves_from_profile_with_no_ai(question: str, tmp_path: Path) -> None:
    ask = MagicMock()
    store = PlaybookStore(root=tmp_path)
    resolver = _resolver(ask=ask, store=store)
    assert resolver.answer(question) == "Acme Corp"
    ask.assert_not_called()
    assert store.load_answers(TEST_PROFILE_ID) == {}  # a fact is never saved as a learned answer


@pytest.mark.parametrize("question", EMPLOYER_QUESTIONS)
def test_current_employer_missing_fails_honestly_with_no_ai_call(question: str, tmp_path: Path) -> None:
    profile = load_profile(TEST_PROFILE_PATH)
    del profile["facts"]["current_employer"]
    ask = MagicMock()
    store = PlaybookStore(root=tmp_path)
    resolver = _resolver(ask=ask, store=store, profile=profile)
    assert resolver.answer(question) is None
    ask.assert_not_called()
    assert store.load_answers(profile_fingerprint(profile)) == {}


def test_current_employer_guard_keeps_other_questions_apart() -> None:
    matcher = _matcher()
    for question in ("Are you authorized to work in the United States?", "Why do you want to work at this company?"):
        result = matcher.match(question)
        assert result is None or result.target != "fact:current_employer", question
    assert matcher.match("Current Company").target == "fact:current_employer"


def test_other_company_questions_still_reach_the_ai(tmp_path: Path) -> None:
    ask = MagicMock(return_value='{"action": "fill_text", "field": "Company website", "value": "https://x.example"}')
    resolver = _resolver(ask=ask, store=PlaybookStore(root=tmp_path))
    resolver.answer("Company website")
    ask.assert_called_once()


# ── Task 20 review: attribute questions about the employer are not the employer's name ──

EMPLOYER_ATTRIBUTE_QUESTIONS = [
    "Most recent company website",
    "Current company website",
    "Current employer address",
    "Present employer's phone",
    "Current company size",
    "Years at current company",
    "Current employer start date",
    "Please present your employer reference",
]


@pytest.mark.parametrize("question", EMPLOYER_ATTRIBUTE_QUESTIONS)
def test_employer_attribute_questions_never_match_the_employer_fact(question: str) -> None:
    result = _matcher().match(question)
    assert result is None or result.target != "fact:current_employer", (question, result)


@pytest.mark.parametrize("question", EMPLOYER_ATTRIBUTE_QUESTIONS)
def test_employer_attribute_questions_still_reach_the_ai(question: str, tmp_path: Path) -> None:
    ask = MagicMock(return_value=f'{{"action": "fill_text", "field": "{question}", "value": "x"}}')
    resolver = _resolver(ask=ask, store=PlaybookStore(root=tmp_path))
    resolver.answer(question)
    ask.assert_called_once()


@pytest.mark.parametrize(
    "question",
    ["Current Company", "Current company name", "What is your current employer?", "What's your current company?"]
    + ["Current or most recent employer", "Current/most recent employer", "Most recent company"],
)
def test_fact_only_covers_the_plain_employer_question(question: str) -> None:
    from jobagent.matcher.resolver import _fact_only

    assert _fact_only(question)


@pytest.mark.parametrize("question", EMPLOYER_ATTRIBUTE_QUESTIONS + ["Previous employer", "Company", "Employer"])
def test_fact_only_does_not_cover_other_questions(question: str) -> None:
    from jobagent.matcher.resolver import _fact_only

    assert not _fact_only(question)


# ── Phase 5 (Task 35): dropdown options ──


def test_map_value_to_option_bare_no_picks_the_one_negative_option() -> None:
    """Real Affirm options: a "No" answer means the one option that says "not"."""
    options = [
        "I have not previously been employed at Affirm",
        "I have been employed at Affirm as a full-time employee",
        "I have been employed at Affirm as an intern",
    ]
    assert map_value_to_option("No", options) == "I have not previously been employed at Affirm"
    assert map_value_to_option("Yes", options) is None  # three affirmative options: never a guess


def test_map_value_to_option_yes_picks_the_one_agreement_option() -> None:
    assert map_value_to_option("Yes", ["I agree", "I do not agree"]) == "I agree"


def test_map_value_to_option_unique_refuses_a_tie() -> None:
    towns = ["Springfield, Missouri, United States", "Springfield, Ohio, United States"]
    assert map_value_to_option("Springfield", towns, unique=True) is None
    assert map_value_to_option("Springfield, Ohio", towns, unique=True) == "Springfield, Ohio, United States"


def test_map_value_to_option_a_decline_maps_to_the_one_decline_option() -> None:
    """Real Reddit/Robinhood EEO options: "Prefer not to say" means "I don't wish to answer"."""
    options = ["Agender", "Female", "Male", "Non-binary", "Not listed", "I don't wish to answer"]
    assert map_value_to_option("Prefer not to say", options) == "I don't wish to answer"
    assert map_value_to_option("Prefer not to say", ["Yes", "No"]) is None  # no decline option: no guess

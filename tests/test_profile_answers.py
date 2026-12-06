"""Task 35: dropdown questions answered from the profile, or refused, with no model call.

Question texts are the real ones from the frozen job set (PHASES.md, Phase 5, Task 33).
"""

from __future__ import annotations

import copy

import pytest

from jobagent.config import TEST_PROFILE_PATH, load_profile
from jobagent.matcher.profile_answers import ProfileAnswer, answer, choose_option, countries_named

PROFILE = load_profile(TEST_PROFILE_PATH)


def _values(question: str, profile: dict = PROFILE) -> tuple[str, ...] | None:
    found = answer(question, profile)
    return None if found is None else found.values


def test_countries_named_reads_us_and_canada_wordings() -> None:
    assert countries_named("Are you legally work authorized to work in the US?") == {"United States"}
    assert countries_named("Which U.S. State or Canadian Province do you reside in?") == {"United States", "Canada"}
    assert countries_named("Are you authorized to work in the country for which you applied?") == set()


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Country*", ("United States",)),
        ("Which U.S. State or Canadian Province do you reside in?*", ("Illinois",)),
        ("Pronouns *", ("they/them",)),
        ("How did you first learn about Affirm as an employer? *", ("Company career site", "Career site")),
        ("Have you previously been employed at Affirm for any length of time?*", ("No",)),
        ("Have you ever worked for Figma before, as an employee or a contractor/consultant? *", ("No",)),
        ("Are you legally work authorized to work in the US?*", ("Yes",)),
        ("Will you now (or in the future) require visa sponsorship in order to work in the US?*", ("No",)),
        # a fact's value is for the home country; Canada comes from by_country
        (
            "Do you now, or will you in the future, require immigration sponsorship to work for Affirm in Canada?*",
            ("Yes",),
        ),
        ("Do you currently live or are you willing to relocate to the job’s location?*", ("Yes",)),
        (
            'By selecting "I agree," I understand that the information I have provided as part of this job '
            "application will be processed in accordance with Reddit's Candidate Privacy Policy. *",
            ("Yes",),
        ),
    ],
)
def test_real_dropdown_questions_are_answered_from_the_profile(question: str, expected: tuple[str, ...]) -> None:
    assert _values(question) == expected


def test_location_search_types_the_city_and_prefers_the_full_place() -> None:
    found = answer("Location (City)*", PROFILE)
    assert found is not None and found.query == "Springfield"
    assert found.values[0] == "Springfield, Illinois, United States"


@pytest.mark.parametrize(
    "question",
    [
        "Are you a member of at least 1 US state bar?*",  # "state" here is not where the applicant lives
        "Do you have a Juris Doctor degree (or foreign equivalent)?*",
        "What is your preferred office location?*",
    ],
)
def test_questions_the_profile_does_not_hold_are_left_to_the_caller(question: str) -> None:
    assert answer(question, PROFILE) is None


def test_a_country_the_profile_does_not_cover_fails_honestly() -> None:
    profile = copy.deepcopy(PROFILE)
    del profile["facts"]["sponsorship_needed"]["by_country"]
    question = "Do you now, or will you in the future, require immigration sponsorship to work for Affirm in Canada?"
    assert _values(question, profile) == ()  # known question, no value: never the US answer, never the model


def test_worked_here_before_without_an_employment_history_fails_honestly() -> None:
    profile = copy.deepcopy(PROFILE)
    del profile["history"]
    assert _values("Have you previously been employed at Affirm for any length of time?", profile) == ()


def test_worked_here_before_is_yes_only_for_a_listed_employer() -> None:
    profile = copy.deepcopy(PROFILE)
    profile["history"]["previous_employers"] = ["Affirm"]
    assert _values("Have you previously been employed at Affirm for any length of time?", profile) == ("Yes",)
    assert _values("Have you ever worked for Figma before?", profile) == ("No",)


def test_a_sensitive_question_with_no_profile_value_fails_honestly() -> None:
    profile = copy.deepcopy(PROFILE)
    del profile["sensitive"]["pronouns"]
    found = answer("Pronouns *", profile)
    assert found == ProfileAnswer("sensitive:pronouns", ())


def test_choose_option_maps_by_meaning_and_refuses_ties() -> None:
    real_source_options = ["Affirm blog", "Affirm’s Career Site", "Glassdoor", "LinkedIn"]
    found = answer("How did you first learn about Affirm as an employer? *", PROFILE)
    assert choose_option(found, real_source_options, "How did you first learn") == "Affirm’s Career Site"
    pronouns = ["He/him/his", "She/her/hers", "They/them/theirs", "I prefer not to say"]
    assert choose_option(answer("Pronouns *", PROFILE), pronouns, "Pronouns") == "They/them/theirs"
    towns = ["Springfield, Missouri, United States", "Springfield, Illinois, United States"]
    assert choose_option(answer("Location (City)", PROFILE), towns, "Location (City)") == towns[1]
    assert choose_option(ProfileAnswer("standard:city", ("Springfield",)), towns, "Location (City)") is None


def test_an_authorization_yes_never_picks_a_sponsorship_option() -> None:
    """V7 opposite pair, unchanged: the guard words still apply to dropdown options."""
    options = ["Yes, but I will require sponsorship", "Yes"]
    found = answer("Are you legally authorized to work in the United States?", PROFILE)
    assert choose_option(found, options, "Are you legally authorized to work in the United States?") == "Yes"


def test_veteran_answers_follow_the_profile_fallbacks_on_real_options() -> None:
    reddit = ["Active Reserve", "Other Protected Veteran", "No military service", "I don't wish to answer"]
    robinhood = [
        "I am on active duty",
        "I have never served in the military",
        "I identify as a non-protected veteran",
        "I don't wish to answer",
    ]
    reddit_q, robinhood_q = "Are you a veteran/have you served in the military? *", "What is your military status?*"
    assert choose_option(answer(reddit_q, PROFILE), reddit, reddit_q) == "No military service"
    assert answer(robinhood_q, PROFILE).source == "sensitive:veteran_status"  # V6, never the model
    assert choose_option(answer(robinhood_q, PROFILE), robinhood, robinhood_q) == "I have never served in the military"

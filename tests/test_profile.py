"""Tests for test_data/profile.json — structure of the single source of all answers."""

from pathlib import Path

from jobagent import config

SECTIONS = {"standard", "facts", "history", "sensitive", "templates"}  # history: Phase 5 (worked here before?)

# Review amendment (a) in specs/validation.md: these are answered from fixed
# test-profile values only, never by AI — the profile must carry all of them.
SENSITIVE_CATEGORIES = {
    "gender",
    "race",
    "disability",
    "veteran_status",
    "salary",
    "how_did_you_hear",
    "lgbtq",
    "pronouns",
    "criminal_record",
    "consent_demographic_data",  # Task 19: the user's setting for the demographic-data consent box
    "consent_privacy_policy",  # Phase 5: the user's setting for a candidate privacy-policy agreement
}


def test_profile_has_exactly_the_five_sections() -> None:
    profile = config.load_profile(config.TEST_PROFILE_PATH)
    assert set(profile) == SECTIONS


def test_standard_section_has_required_fields_and_existing_resume() -> None:
    standard = config.load_profile(config.TEST_PROFILE_PATH)["standard"]
    for key in ("full_name", "email", "phone", "city", "resume_path"):
        assert standard[key], f"standard.{key} must be set"
    resume = Path(standard["resume_path"])
    assert resume == config.TEST_PROFILE_PATH.parent / "resume.pdf"
    assert resume.is_file(), f"resume_path must point to an existing file: {resume}"


def test_every_fact_has_a_value_and_accepted_wordings() -> None:
    facts = config.load_profile(config.TEST_PROFILE_PATH)["facts"]
    assert facts, "profile must define at least one fact"
    for key, fact in facts.items():
        assert fact["value"], f"facts.{key}.value must be set"
        wordings = fact["accepted_wordings"]
        assert wordings, f"facts.{key}.accepted_wordings must be non-empty"
        assert all(isinstance(w, str) and w.strip() for w in wordings), f"facts.{key} wordings must be strings"


def test_sensitive_categories_all_present_as_fixed_values() -> None:
    sensitive = config.load_profile(config.TEST_PROFILE_PATH)["sensitive"]
    assert set(sensitive) == SENSITIVE_CATEGORIES
    for key, value in sensitive.items():
        # one fixed string, or (Phase 5) a list of fixed fallbacks for dropdowns — never empty
        values = value if isinstance(value, list) else [value]
        assert values and all(isinstance(v, str) and v.strip() for v in values), f"sensitive.{key} must be fixed"


def test_templates_are_non_empty_strings() -> None:
    templates = config.load_profile(config.TEST_PROFILE_PATH)["templates"]
    assert templates, "profile must define free-text templates"
    for key, text in templates.items():
        assert isinstance(text, str) and text.strip(), f"templates.{key} must be a non-empty string"

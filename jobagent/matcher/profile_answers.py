"""Answer a dropdown question from the profile — or say it cannot — with no model call (Phase 5, Task 35).

`answer()` returns None when the profile has nothing to say (the question may then go to the one bounded
model call of Task 37, if it is not sensitive), or a `ProfileAnswer` whose `values` are the profile's
answers in order of preference. An answer with no values means the profile *should* answer this question
but cannot (a sensitive question with no profile value, sponsorship for a country the profile does not
cover, "worked here before" with no employment history): the field fails honestly and the model is never
asked. Order encodes the rules: V6 sensitive questions first, then the fixed profile keys (worked here
before, country, state/province, city), then profile facts through the V7 matcher, country-aware.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from jobagent.matcher.mapping import forbidden_options_for, map_value_to_option
from jobagent.matcher.matcher import QuestionMatcher
from jobagent.matcher.normalize import normalize

# country → the words that name it in a question (after normalize(): "U.S." / "US" / "USA" are "united states")
COUNTRY_WORDS: dict[str, tuple[str, ...]] = {
    "United States": ("united states", "america"),
    "Canada": ("canada", "canadian"),
    "United Kingdom": ("united kingdom", "uk", "britain", "england"),
    "Mexico": ("mexico",),
    "Germany": ("germany",),
    "Ireland": ("ireland",),
    "India": ("india",),
    "Pakistan": ("pakistan",),
    "Australia": ("australia",),
}
DEFAULT_COUNTRY = "United States"  # a fact's plain `value` is for this country unless standard.country says otherwise

# words that make a "country"/"state" question about something other than where the applicant lives
_NOT_RESIDENCE = frozenset(
    {"citizen", "citizenship", "nationality", "birth", "born", "authorized", "authorization", "sponsorship", "visa"}
)
_RESIDENCE = frozenset({"reside", "resident", "residence", "live", "located", "based", "home", "current"})
_WORKED_HERE = re.compile(r"\b(?:previously|ever|before|formerly|past)\b")
_WORK_WORDS = re.compile(r"\b(?:employed|worked|work|employee)\b")


@dataclass(frozen=True)
class ProfileAnswer:
    """The profile's answers for one question, best first; `query` is typed into an async (search) list."""

    source: str  # "sensitive:<key>" | "standard:<key>" | "fact:<key>" | "history:previous_employers"
    values: tuple[str, ...]
    query: str | None = None


def countries_named(question: str) -> set[str]:
    text = f" {normalize(question)} "
    return {country for country, words in COUNTRY_WORDS.items() if any(f" {w} " in text for w in words)}


def _values(raw: Any) -> tuple[str, ...]:
    """A profile value may be one string or a list of fallbacks (the first one that maps wins)."""
    if raw is None or raw == "":
        return ()
    if isinstance(raw, list | tuple):
        return tuple(str(v) for v in raw if str(v).strip())
    return (str(raw),)


def fact_values(fact: dict[str, Any], question: str, home_country: str) -> tuple[str, ...]:
    """A fact's answer for this question: `value` for the home country, `by_country[c]` for another one;
    a country the profile does not cover → () (fail honestly, never guess)."""
    named = countries_named(question)
    if not named or home_country in named:
        return _values(fact.get("value"))
    by_country = fact.get("by_country") or {}
    for country in sorted(named):
        if country in by_country:
            return _values(by_country[country])
    return ()


def answer(question: str, profile: dict[str, Any], *, matcher: QuestionMatcher | None = None) -> ProfileAnswer | None:
    """The profile's answer to a dropdown question (see module docstring); never calls a model."""
    from jobagent.baseline.agent_a import _sensitive_key  # agent_a imports this module: import late

    standard = profile.get("standard", {})
    facts = profile.get("facts", {})
    home = str(standard.get("country") or DEFAULT_COUNTRY)
    norm = normalize(question)
    tokens = set(norm.split())

    # V6: sensitive questions take the fixed profile value or fail — never the model
    sensitive_key = _sensitive_key(question)
    if sensitive_key is not None:
        return ProfileAnswer(f"sensitive:{sensitive_key}", _values(profile.get("sensitive", {}).get(sensitive_key)))

    # "have you (ever / previously) worked for <company>": from the employment history, per company
    if _WORKED_HERE.search(norm) and _WORK_WORDS.search(norm) and not tokens & _NOT_RESIDENCE:
        history = profile.get("history")
        if not isinstance(history, dict) or "previous_employers" not in history:
            return ProfileAnswer("history:previous_employers", ())
        worked = any(
            str(name).strip() and re.search(rf"\b{re.escape(normalize(str(name)))}\b", norm)
            for name in history["previous_employers"]
        )
        return ProfileAnswer("history:previous_employers", ("Yes" if worked else "No",))

    # where the applicant lives: a bare label ("Country", "State/Province") or a question that says so —
    # never "a member of a US state bar" or "the country for which you applied"
    about_residence = len(tokens) <= 3 or bool(tokens & _RESIDENCE) or norm.startswith("location")
    if about_residence and not tokens & _NOT_RESIDENCE:
        if "country" in tokens:
            return ProfileAnswer("standard:country", _values(standard.get("country")))
        if tokens & {"state", "province", "region"}:
            return ProfileAnswer("standard:region", _values(standard.get("region")))
        if norm.startswith("location") or "city" in tokens:
            city = str(standard.get("city") or "").strip()
            if not city:
                return ProfileAnswer("standard:city", ())
            region, country = str(standard.get("region") or ""), str(standard.get("country") or "")
            full = ", ".join(part for part in (city, region, country) if part)
            # the most specific wording first; a bare city only maps when it is the one option naming it
            return ProfileAnswer("standard:city", tuple(dict.fromkeys((full, f"{city}, {region}", city))), query=city)

    # profile facts through the V7 matcher (threshold, guard words, opposite pairs), country-aware
    result = (matcher or QuestionMatcher(profile=profile)).match(question)
    if result is not None and result.target.startswith("fact:"):
        fact = facts.get(result.target.split(":", 1)[1])
        if isinstance(fact, dict):
            return ProfileAnswer(result.target, fact_values(fact, question, home))
    return None


def choose_option(found: ProfileAnswer, options: Sequence[str], question: str) -> str | None:
    """The one live option meaning the profile's answer (V7: by meaning, guard words, no ties); else None."""
    forbidden = forbidden_options_for(question)
    for value in found.values:
        option = map_value_to_option(value, options, forbidden=forbidden, unique=True)
        if option is not None:
            return option
    return None

"""Value → dropdown-option mapping by meaning (V7: never raw string equality alone).

Opposite pairs: an answer from one side can never satisfy the other — a negation
mismatch ("not" present on one side only) excludes the twin option, and
`forbidden_options_for` carries the guard words (a "yes" for authorized-to-work
can never select a sponsorship-required option).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from jobagent.matcher.normalize import has_negation, normalize, similarity

# question guards → option words that would contradict the OTHER side of the pair
_QUESTION_FORBIDDEN: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ((("authorized",), ("sponsorship", "visa")),)


def forbidden_options_for(question: str) -> tuple[str, ...]:
    """Option substrings that may never be selected for this question (V7 guards)."""
    normalized = normalize(question)
    tokens = set(normalized.split())
    for question_words, forbidden in _QUESTION_FORBIDDEN:
        if all(word in tokens for word in question_words):
            return forbidden
    return ()


def _conflict(value_norm: str, option_norm: str) -> bool:
    """Opposite sides of a pair: negation present on exactly one of value/option.

    Inputs are already normalized — uses has_negation to skip the second pass.
    """
    return has_negation(value_norm) != has_negation(option_norm)


# a value or option that declines to answer ("Prefer not to say" ≡ "I don't wish to answer"), after normalize()
_DECLINE = re.compile(
    r"\b(?:prefer not|rather not|do not wish|decline|choose not|not to (?:answer|say|disclose|self identify))\b"
)
# options that say "yes" to an agreement (a consent dropdown offers "I agree", not "Yes")
_AGREEMENT = ("yes", "i agree", "i accept", "i acknowledge", "i consent", "i understand")


def map_value_to_option(
    value: str,
    options: Sequence[str],
    *,
    forbidden: Sequence[str] = (),
    unique: bool = False,
) -> str | None:
    """Pick the option that means `value`; None when nothing eligible matches.

    Order: exact normalized equality → value tokens contained in the option →
    a bare Yes/No with exactly one eligible option (the negation filter already
    removed the other side: "No" → "I have not previously been employed at …")
    or, for "Yes", exactly one agreement option ("I agree") → best similarity ≥
    threshold (0.82, shared with the matcher). Ineligible: negation-conflicting
    twins and options carrying `forbidden` guard words. `unique` (custom
    dropdowns, Phase 5): a tie between equally specific options is no match —
    "Springfield" among several Springfields is never a guess.
    """
    value_norm = normalize(value)
    value_tokens = set(value_norm.split())
    forbidden_norm = [normalize(word) for word in forbidden]

    eligible: list[str] = []
    opposite = 0  # options dropped as the other side of the pair
    for option in options:
        option_norm = normalize(option)
        if _conflict(value_norm, option_norm):
            opposite += 1
            continue
        if any(word and word in option_norm for word in forbidden_norm):
            continue
        eligible.append(option)
    if not eligible:
        return None

    for option in eligible:
        if normalize(option) == value_norm:
            return option
    supersets = [option for option in eligible if value_tokens and value_tokens <= set(normalize(option).split())]
    if supersets:
        # most specific match wins (fewest extra tokens), not merely the first
        size = min(len(set(normalize(option).split())) for option in supersets)
        best = [option for option in supersets if len(set(normalize(option).split())) == size]
        if unique and len(best) > 1:
            return None
        return best[0]
    if _DECLINE.search(value_norm):
        declining = [option for option in eligible if _DECLINE.search(normalize(option))]
        if len(declining) == 1:
            return declining[0]  # one meaning, many wordings — only when exactly one option declines
    if value_norm in {"yes", "no"}:
        if len(eligible) == 1 and opposite:
            return eligible[0]  # the other side was there and was excluded by meaning — never a lone leftover
        if value_norm == "yes":
            agreeing = [option for option in eligible if normalize(option).startswith(_AGREEMENT)]
            if len(agreeing) == 1:
                return agreeing[0]
        return None  # a bare yes/no among several options of the same side is never a similarity guess
    best = max(eligible, key=lambda option: similarity(value, option))
    if similarity(value, best) >= 0.82:
        return best
    return None

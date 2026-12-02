"""Value → dropdown-option mapping by meaning (V7: never raw string equality alone).

Opposite pairs: an answer from one side can never satisfy the other — a negation
mismatch ("not" present on one side only) excludes the twin option, and
`forbidden_options_for` carries the guard words (a "yes" for authorized-to-work
can never select a sponsorship-required option).
"""

from __future__ import annotations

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


def map_value_to_option(
    value: str,
    options: Sequence[str],
    *,
    forbidden: Sequence[str] = (),
) -> str | None:
    """Pick the option that means `value`; None when nothing eligible matches.

    Order: exact normalized equality → value tokens contained in the option →
    best similarity ≥ threshold (0.82, shared with the matcher). Ineligible:
    negation-conflicting twins and options carrying `forbidden` guard words.
    """
    value_norm = normalize(value)
    value_tokens = set(value_norm.split())
    forbidden_norm = [normalize(word) for word in forbidden]

    eligible: list[str] = []
    for option in options:
        option_norm = normalize(option)
        if _conflict(value_norm, option_norm):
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
        return min(supersets, key=lambda option: len(set(normalize(option).split())))
    best = max(eligible, key=lambda option: similarity(value, option))
    if similarity(value, best) >= 0.82:
        return best
    return None

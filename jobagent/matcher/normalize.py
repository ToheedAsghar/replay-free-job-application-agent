"""Question normalization and similarity scoring for the matcher (V7 threshold applies here)."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

# plan-seeded synonyms: US ↔ United States, "right to work" ↔ "authorized to work"
# (applied longest-phrase-first after punctuation folding); contractions are folded
# to their negated forms so negation checks see them
SYNONYMS: tuple[tuple[str, str], ...] = (
    ("right to work", "authorized to work"),
    ("doesnt", "does not"),
    ("dont", "do not"),
    ("wont", "will not"),
    ("cant", "cannot"),
    ("u s", "united states"),
    ("usa", "united states"),
    ("us", "united states"),
    ("e mail", "email"),
)

# negation markers — "not"/"cannot" arrive via SYNONYMS for contractions like "don't"
_NEGATION = frozenset({"not", "no", "never", "dont", "doesnt", "wont", "cant", "cannot", "unable"})


def normalize(text: str) -> str:
    """casefold → apostrophes removed → punctuation to spaces → synonyms → whitespace."""
    folded = text.casefold().replace("'", "").replace("’", "")
    folded = re.sub(r"[^a-z0-9]+", " ", folded)
    folded = re.sub(r"\s+", " ", folded).strip()
    for source, target in sorted(SYNONYMS, key=lambda pair: -len(pair[0])):
        folded = re.sub(rf"\b{re.escape(source)}\b", target, folded)
    return re.sub(r"\s+", " ", folded).strip()


def negated(text: str) -> bool:
    """True when the text carries a negation marker (after normalization)."""
    return has_negation(normalize(text))


def has_negation(normalized_text: str) -> bool:
    """Negation check on ALREADY-normalized text — no second normalize() pass."""
    return bool(set(normalized_text.split()) & _NEGATION)


def conflicts(left: str, right: str) -> bool:
    """Opposite sides of a pair: negation present on exactly one side."""
    return negated(left) != negated(right)


def similarity(left: str, right: str) -> float:
    """0.0–1.0 match score: rapidfuzz token-set + ratio + Jaccard token overlap, max of the three.

    Guard against token_set_ratio's subset inflation: when one side's tokens are a
    strict subset of the other's AND the smaller side is ≤ 2 tokens (e.g. bare
    "relocate" inside a long unrelated question), token-set is not consulted.
    """
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    tokens_a, tokens_b = set(a.split()), set(b.split())
    jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    ratio = fuzz.ratio(a, b) / 100.0
    if tokens_a == tokens_b:
        return 1.0
    strict_subset = tokens_a < tokens_b or tokens_b < tokens_a
    if strict_subset and min(len(tokens_a), len(tokens_b)) <= 2:
        return max(ratio, jaccard)
    return max(fuzz.token_set_ratio(a, b) / 100.0, ratio, jaccard)

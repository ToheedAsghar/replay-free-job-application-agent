"""Question normalization and similarity scoring for the matcher (V7 threshold applies here)."""

from __future__ import annotations

import re

from rapidfuzz import fuzz

# plan-seeded synonyms: US ↔ United States, "right to work" ↔ "authorized to work"
# (applied longest-phrase-first after punctuation folding)
SYNONYMS: tuple[tuple[str, str], ...] = (
    ("right to work", "authorized to work"),
    ("u s", "united states"),
    ("usa", "united states"),
    ("us", "united states"),
    ("e mail", "email"),
)


def normalize(text: str) -> str:
    """casefold → punctuation to spaces → synonym expansion → collapsed whitespace."""
    folded = re.sub(r"[^a-z0-9]+", " ", text.casefold())
    folded = re.sub(r"\s+", " ", folded).strip()
    for source, target in sorted(SYNONYMS, key=lambda pair: -len(pair[0])):
        folded = re.sub(rf"\b{re.escape(source)}\b", target, folded)
    return re.sub(r"\s+", " ", folded).strip()


def similarity(left: str, right: str) -> float:
    """0.0–1.0 match score: rapidfuzz token-set + ratio + Jaccard token overlap, max of the three."""
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    tokens_a, tokens_b = set(a.split()), set(b.split())
    jaccard = len(tokens_a & tokens_b) / len(tokens_a | tokens_b)
    return max(fuzz.token_set_ratio(a, b) / 100.0, fuzz.ratio(a, b) / 100.0, jaccard)

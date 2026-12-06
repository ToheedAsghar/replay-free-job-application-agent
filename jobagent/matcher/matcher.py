"""Question matcher: page question → known target (fact / sensitive / template / saved).

V7 (specs/validation.md): minimum score **0.82** (tuned by tests/test_matcher.py),
guard keywords pin a question's meaning so a cross-pair match is rejected, and a
forced match at any score is forbidden. No embeddings — tests pass without them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jobagent.matcher.normalize import conflicts, normalize, similarity

DEFAULT_THRESHOLD = 0.82
CANONICAL_PATH = Path(__file__).resolve().parent / "canonical.json"

# guard keywords per fact: the words that pin a question to that fact's meaning.
# ("right to work" is covered by normalize()'s synonym → "authorized").
_FACT_GUARDS: dict[str, tuple[str, ...]] = {
    "work_authorization": ("authorized",),
    "sponsorship_needed": ("sponsorship", "visa"),
    "veteran_status": ("veteran", "military"),
    "willing_to_relocate": ("relocate", "relocation"),
    "current_employer": ("employer", "current company", "most recent company"),
}

# words that turn a question ABOUT a fact's subject into a different question: "most recent
# company website" is not "most recent company". A fact never claims a question carrying one.
_FACT_QUALIFIERS: dict[str, frozenset[str]] = {
    "current_employer": frozenset(
        {
            "website",
            "url",
            "address",
            "phone",
            "email",
            "size",
            "years",
            "year",
            "months",
            "duration",
            "length",
            "date",
            "start",
            "end",
            "title",
            "role",
            "salary",
            "location",
            "city",
            "industry",
            "reference",
            "manager",
            "supervisor",
            "contact",
        }
    ),
}


def load_canonical(path: Path | None = None) -> list[dict[str, str]]:
    """Load the committed real-Greenhouse canonical question bank (offline fixture)."""
    data = json.loads((path or CANONICAL_PATH).read_text(encoding="utf-8"))
    return list(data["questions"])


@dataclass(frozen=True)
class MatchResult:
    """A match at or above the threshold: where it landed and how confident."""

    target: str  # "fact:…" | "sensitive:…" | "template:…" | "saved"
    score: float
    matched: str  # the candidate text that matched
    answer: str | None = None  # set for "saved" (the stored value)


def _guard_facts(text: str) -> frozenset[str]:
    """Which facts' guard words appear in this text (normalized)."""
    normalized = normalize(text)
    tokens = set(normalized.split())
    hits: set[str] = set()
    for fact, words in _FACT_GUARDS.items():
        for word in words:
            if (" " in word and word in normalized) or word in tokens:
                hits.add(fact)
    return frozenset(hits)


def _guard_blocked(question: str, target_fact: str) -> bool:
    """True when the question carries ANOTHER fact's guard words (V7 cross-pair rejection),
    or a qualifier word that makes it a different question about the same subject."""
    if _guard_facts(question) - {target_fact}:
        return True
    qualifiers = _FACT_QUALIFIERS.get(target_fact, frozenset())
    return bool(qualifiers & set(normalize(question).split()))


class QuestionMatcher:
    """Scores a page question against facts' wordings, the canonical bank, and saved answers."""

    def __init__(
        self,
        *,
        profile: dict[str, Any],
        canonical: Sequence[dict[str, str]] | None = None,
        threshold: float = DEFAULT_THRESHOLD,
    ) -> None:
        self.profile = profile
        self.threshold = threshold
        self.canonical = list(canonical) if canonical is not None else load_canonical()
        # candidate order is deterministic: facts → canonical; saved answers are
        # consulted first at match time so a stored answer wins score ties
        self._candidates: list[tuple[str, str]] = []
        for fact_key, fact in profile.get("facts", {}).items():
            for wording in fact.get("accepted_wordings", []):
                self._candidates.append((str(wording), f"fact:{fact_key}"))
        for entry in self.canonical:
            self._candidates.append((entry["text"], entry["target"]))

    def match(self, question: str, *, saved: Mapping[str, str] | None = None) -> MatchResult | None:
        """Best candidate at ≥ threshold, or None (no forced matches — V7)."""
        best: MatchResult | None = None
        best_score = -1.0

        def consider(text: str, target: str, answer: str | None = None) -> None:
            nonlocal best, best_score
            score = similarity(question, text)
            if score < self.threshold or score <= best_score:
                return
            if conflicts(question, text):
                return  # V7: opposite sides of a negation pair never match
            if target.startswith("fact:"):
                if _guard_blocked(question, target.split(":", 1)[1]):
                    return
            elif _guard_facts(question) != _guard_facts(text):
                return  # V7 guard parity: saved/sensitive matches may not cross pairs either
            best = MatchResult(target=target, score=score, matched=text, answer=answer)
            best_score = score

        for saved_question, value in (saved or {}).items():
            consider(saved_question, "saved", answer=value)
        for text, target in self._candidates:
            consider(text, target)
        return best
